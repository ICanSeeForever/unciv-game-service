import com.badlogic.gdx.utils.Json;
import com.badlogic.gdx.utils.JsonReader;
import com.badlogic.gdx.utils.JsonValue;
import com.badlogic.gdx.utils.JsonWriter;
import com.unciv.UncivGame;
import com.unciv.json.UncivJsonKt;
import com.unciv.logic.GameInfo;
import com.unciv.logic.files.UncivFiles;
import com.unciv.logic.GameStarter;
import com.unciv.logic.civilization.Civilization;
import com.unciv.logic.map.MapParameters;
import com.unciv.logic.map.TileMap;
import com.unciv.logic.map.mapgenerator.MapGenerator;
import com.unciv.logic.map.tile.Tile;
import com.unciv.models.metadata.GameParameters;
import com.unciv.models.metadata.GameSettings;
import com.unciv.models.metadata.GameSetupInfo;
import com.unciv.models.metadata.Player;
import com.unciv.models.ruleset.Ruleset;
import com.unciv.models.ruleset.RulesetCache;
import com.unciv.models.ruleset.nation.Nation;
import com.unciv.models.ruleset.unique.GameContext;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.lang.reflect.Modifier;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/**
 * Offline checkpoint of native GameStarter, before its first setTransients / units /
 * discoveries. Run with the selected engine's extracted jsons/ and installed mods/.
 *
 * stage CONFIG OUTPUT_DIR -> staged.json (GameInfo-shaped JSON plus _duelStaging).
 * finalize STAGED_JSON CONFIG OUTPUT_DIR -> game.json and preview.json (plain JSON).
 *
 * The policy may edit tile terrain in staged.json, but must preserve _duelStaging,
 * civilizations, gameParameters and startingLocations. Finalization never generates
 * a map, authenticates, uploads, writes settings, or enters a game turn.
 *
 * This deliberately uses the engine's private startup methods. An incompatible
 * engine fails closed instead of falling back to an ordinary uploaded game.
 */
public final class DuelStaging {
    private static final String META = "_duelStaging";
    private static final int FORMAT = 1;
    private static final class StageRejected extends RuntimeException {
        StageRejected(String message) { super(message); }
    }

    private static Json json() {
        Json j = UncivJsonKt.json();
        j.setOutputType(JsonWriter.OutputType.json);
        return j;
    }

    private static String read(Path p) throws Exception {
        return new String(Files.readAllBytes(p), StandardCharsets.UTF_8);
    }

    private static void write(Path p, String s) throws Exception {
        Files.write(p, s.getBytes(StandardCharsets.UTF_8));
    }

    private static Object invoke(GameStarter starter, String name, Class<?>[] types, Object... args)
            throws Exception {
        Method m = GameStarter.class.getDeclaredMethod(name, types);
        m.setAccessible(true);
        try {
            return m.invoke(starter, args);
        } catch (java.lang.reflect.InvocationTargetException e) {
            Throwable cause = e.getCause();
            if (cause instanceof Exception) throw (Exception) cause;
            throw new RuntimeException(name + " failed", cause);
        }
    }

    private static void invoke(GameStarter starter, String name) throws Exception {
        invoke(starter, name, new Class<?>[0]);
    }

    private static Field field(Class<?> type, String name) throws Exception {
        Field f = type.getDeclaredField(name);
        f.setAccessible(true);
        return f;
    }

    // Only GameStarter allocation is bypassed: its constructor performs the entire
    // startup, so invoking it would cross the checkpoint before policy can run.
    private static GameStarter starter(GameSetupInfo setup, GameInfo gi, Ruleset rules)
            throws Exception {
        Class<?> unsafeClass = Class.forName("sun.misc.Unsafe");
        Object unsafe = field(unsafeClass, "theUnsafe").get(null);
        GameStarter s = (GameStarter) unsafeClass.getMethod("allocateInstance", Class.class)
                .invoke(unsafe, GameStarter.class);
        field(GameStarter.class, "gameSetupInfo").set(s, setup);
        field(GameStarter.class, "gameInfo").set(s, gi);
        field(GameStarter.class, "ruleset").set(s, rules);
        GameContext context = new GameContext(null, null, null, null, null, null,
                null, null, null, null, gi, false);
        Object rng = GameContext.class.getDeclaredMethod("stateBasedRandom$default",
                GameContext.class, String.class, int.class, int.class, Object.class)
                .invoke(null, context, "GameStarter", 0, 2, null);
        field(GameStarter.class, "rng").set(s, rng);
        return s;
    }

    private static String jarIdentity() throws Exception {
        Path jar = Paths.get(GameStarter.class.getProtectionDomain().getCodeSource().getLocation().toURI());
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        try (java.io.InputStream in = Files.newInputStream(jar)) {
            byte[] buf = new byte[65536];
            int n;
            while ((n = in.read(buf)) != -1) digest.update(buf, 0, n);
        }
        StringBuilder out = new StringBuilder();
        for (byte b : digest.digest()) out.append(String.format("%02x", b & 255));
        return out.toString();
    }

    private static JsonValue rngState(GameStarter s) throws Exception {
        Object rng = field(GameStarter.class, "rng").get(s);
        if (!rng.getClass().getName().equals("kotlin.random.XorWowRandom"))
            throw new IllegalStateException("Unsupported checkpoint RNG: " + rng.getClass());
        JsonValue state = new JsonValue(JsonValue.ValueType.object);
        for (Field f : rng.getClass().getDeclaredFields()) {
            if (Modifier.isStatic(f.getModifiers())) continue;
            if (f.getType() != int.class) throw new IllegalStateException("Unknown RNG state field: " + f);
            f.setAccessible(true);
            state.addChild(f.getName(), new JsonValue(f.getInt(rng)));
        }
        return state;
    }

    private static void restoreRng(GameStarter s, JsonValue state) throws Exception {
        Object rng = field(GameStarter.class, "rng").get(s);
        JsonValue expected = rngState(s);
        if (state.size != expected.size) throw new IllegalArgumentException("Invalid RNG state");
        for (JsonValue v = expected.child; v != null; v = v.next)
            field(rng.getClass(), v.name).setInt(rng, state.getInt(v.name));
    }

    private static GameSetupInfo setup(JsonValue config) {
        Json j = json();
        GameParameters gp = config.has("gameParameters")
                ? j.fromJson(GameParameters.class, config.get("gameParameters").toJson(JsonWriter.OutputType.json))
                : new GameParameters();
        MapParameters mp = config.has("mapParameters")
                ? j.fromJson(MapParameters.class, config.get("mapParameters").toJson(JsonWriter.OutputType.json))
                : new MapParameters();
        if (!mp.getName().isEmpty())
            throw new IllegalArgumentException("Duel staging accepts generated maps only (mapParameters.name must be empty)");
        // Unlike GUI startup, never silently drop missing mods or substitute a ruleset.
        if (!RulesetCache.INSTANCE.containsKey(gp.getBaseRuleset()))
            throw new IllegalArgumentException("Missing base ruleset: " + gp.getBaseRuleset());
        for (String mod : gp.getMods()) {
            if (!RulesetCache.INSTANCE.containsKey(mod))
                throw new IllegalArgumentException("Missing mod: " + mod);
            if (RulesetCache.INSTANCE.get(mod).getModOptions().isBaseRuleset())
                gp.setBaseRuleset(mod);
        }
        return new GameSetupInfo(gp, mp);
    }

    private static String configIdentity(GameSetupInfo setup) {
        // No serverPassword: it is not read, persisted or needed for offline work.
        return json().toJson(setup);
    }

    private static boolean sameJson(JsonValue a, JsonValue b) {
        if (a == null || b == null) return a == b;
        if (a.isObject() && b.isObject()) {
            if (a.size != b.size) return false;
            for (JsonValue child = a.child; child != null; child = child.next)
                if (!sameJson(child, b.get(child.name))) return false;
            return true;
        }
        if (a.isArray() && b.isArray()) {
            if (a.size != b.size) return false;
            JsonValue left = a.child, right = b.child;
            while (left != null) {
                if (!sameJson(left, right)) return false;
                left = left.next;
                right = right.next;
            }
            return true;
        }
        if (a.isNumber() && b.isNumber()) return Double.compare(a.asDouble(), b.asDouble()) == 0;
        return a.type() == b.type() && a.toJson(JsonWriter.OutputType.json).equals(b.toJson(JsonWriter.OutputType.json));
    }

    private static boolean matches(String saved, JsonValue actual) {
        return sameJson(new JsonReader().parse(saved), actual);
    }

    private static void requirePristine(GameInfo gi) {
        JsonValue state = new JsonReader().parse(json().toJson(gi));
        for (JsonValue civ = state.get("civilizations").child; civ != null; civ = civ.next) {
            for (String name : new String[] {"exploredTiles", "naturalWonders", "cities", "notifications"}) {
                JsonValue value = civ.get(name);
                if (value != null && value.size > 0)
                    throw new IllegalArgumentException("Checkpoint has pre-existing civ state: " + name);
            }
        }
        for (JsonValue tile = state.get("tileMap").get("tileList").child; tile != null; tile = tile.next) {
            JsonValue explored = tile.get("exploredBy");
            if (explored != null && explored.size > 0)
                throw new IllegalArgumentException("Checkpoint contains explored tiles");
        }
        for (Tile tile : gi.getTileMap().getTileList())
            if (tile.getUnits().iterator().hasNext())
                throw new IllegalArgumentException("Checkpoint contains units");
        if (gi.getTurns() != 0) throw new IllegalArgumentException("Checkpoint is not turn zero");
    }

    private static void requireStarts(GameInfo gi, Ruleset rules) throws Exception {
        Set<String> seen = new HashSet<>();
        JsonValue map = new JsonReader().parse(json().toJson(gi.getTileMap()));
        JsonValue starts = map.get("startingLocations");
        if (starts != null) {
            for (JsonValue start = starts.child; start != null; start = start.next) {
                String nation = start.getString("nation");
                if (!seen.add(nation)) throw new IllegalArgumentException("Ambiguous start for " + nation);
            }
        }
        for (Civilization civ : gi.getCivilizations()) {
            // Civilization's cached flags are transient and false after deserialize.
            // Resolve the effective Nation without initializing visibility or units.
            Nation nation = rules.getNations().get(civ.getCivName());
            if (nation == null)
                throw new IllegalArgumentException("Missing nation in effective ruleset: " + civ.getCivName());
            if (!nation.isBarbarian() && !nation.isSpectator() && !seen.contains(civ.getCivName()))
                throw new IllegalArgumentException("Map generator did not place a start for " + civ.getCivName());
        }
    }

    @SuppressWarnings("unchecked")
    private static void stage(JsonValue config, Path out) throws Exception {
        GameSetupInfo setup = setup(config);
        String configIdentity = configIdentity(setup);
        Ruleset rules = RulesetCache.INSTANCE.getComplexRuleset(setup.getGameParameters());
        if (!rules.getSpeeds().containsKey(setup.getGameParameters().getSpeed()))
            setup.getGameParameters().setSpeed(rules.getSpeeds().keySet().iterator().next());
        GameInfo gi = new GameInfo();
        gi.setGameParameters(setup.getGameParameters());
        GameStarter s = starter(setup, gi, rules);
        List<Player> chosen = (List<Player>) invoke(s, "chooseCivilizations",
                new Class<?>[] {boolean.class}, false);
        invoke(s, "addCivilizations", new Class<?>[] {List.class}, chosen);
        TileMap map = new MapGenerator(rules, null).generateMap(setup.getMapParameters(),
                setup.getGameParameters(), gi);
        map.setMapParameters(setup.getMapParameters());
        // Exactly the same clear/re-add boundary as GameStarter's constructor.
        gi.getCivilizations().clear();
        gi.setTileMap(map);
        map.setGameInfo(gi);
        field(GameStarter.class, "tileMap").set(s, map);
        invoke(s, "addCivilizations", new Class<?>[] {List.class}, chosen);
        requirePristine(gi);
        try { requireStarts(gi, rules); }
        catch (IllegalArgumentException invalidMap) { throw new StageRejected(invalidMap.getMessage()); }
        JsonValue root = new JsonReader().parse(json().toJson(gi));
        JsonValue meta = new JsonValue(JsonValue.ValueType.object);
        meta.addChild("format", new JsonValue(FORMAT));
        meta.addChild("engineSha256", new JsonValue(jarIdentity()));
        meta.addChild("config", new JsonValue(configIdentity));
        meta.addChild("rng", rngState(s));
        // Protect game identity / civ selection and starts while permitting tile edits.
        meta.addChild("gameId", new JsonValue(gi.getGameId()));
        meta.addChild("civilizations", new JsonValue(root.get("civilizations").toJson(JsonWriter.OutputType.json)));
        meta.addChild("gameParameters", new JsonValue(root.get("gameParameters").toJson(JsonWriter.OutputType.json)));
        meta.addChild("startingLocations", new JsonValue(root.get("tileMap").get("startingLocations").toJson(JsonWriter.OutputType.json)));
        meta.addChild("mapParameters", new JsonValue(root.get("tileMap").get("mapParameters").toJson(JsonWriter.OutputType.json)));
        root.addChild(META, meta);
        write(out.resolve("staged.json"), root.toJson(JsonWriter.OutputType.json));
        System.out.println("DUEL_STAGING_JSON={\"status\":\"staged\",\"file\":\"staged.json\"}");
    }

    private static void finish(Path staged, JsonValue config, Path out) throws Exception {
        JsonValue root = new JsonReader().parse(read(staged));
        JsonValue meta = root.remove(META);
        if (meta == null || meta.getInt("format") != FORMAT)
            throw new IllegalArgumentException("Not a DuelStaging checkpoint");
        if (!meta.getString("engineSha256").equals(jarIdentity()))
            throw new IllegalArgumentException("Checkpoint engine JAR differs from runtime");
        GameSetupInfo requested = setup(config);
        if (!matches(meta.getString("config"), new JsonReader().parse(configIdentity(requested))))
            throw new IllegalArgumentException("Configuration changed since stage");
        for (String name : new String[] {"civilizations", "gameParameters"}) {
            if (!matches(meta.getString(name), root.get(name)))
                throw new IllegalArgumentException("Checkpoint changed protected field: " + name);
        }
        for (String name : new String[] {"startingLocations", "mapParameters"}) {
            if (!matches(meta.getString(name), root.get("tileMap").get(name)))
                throw new IllegalArgumentException("Checkpoint changed protected field: " + name);
        }
        GameInfo gi = json().fromJson(GameInfo.class, root.toJson(JsonWriter.OutputType.json));
        if (!meta.getString("gameId").equals(gi.getGameId()))
            throw new IllegalArgumentException("Checkpoint gameId changed");
        requirePristine(gi);
        Ruleset rules = RulesetCache.INSTANCE.getComplexRuleset(gi.getGameParameters());
        requireStarts(gi, rules);
        TileMap map = gi.getTileMap();
        GameSetupInfo setup = new GameSetupInfo(gi.getGameParameters(), map.getMapParameters());
        GameStarter s = starter(setup, gi, rules);
        restoreRng(s, meta.get("rng"));
        field(GameStarter.class, "tileMap").set(s, map);
        map.setGameInfo(gi);
        if (map.getContinentSizes().isEmpty())
            map.assignContinents(TileMap.AssignContinentsMode.Ensure);
        gi.setHistoryStartTurn(0);
        map.setTransients(rules, true);
        map.setStartingLocationsTransients();
        gi.setDifficulty(gi.getGameParameters().getDifficulty());
        gi.setTransients();
        invoke(s, "addCivStartingUnits");
        invoke(s, "addCivPolicies");
        invoke(s, "addCivTechs");
        invoke(s, "addCivStats");
        map.clearStartingLocations();
        for (Tile tile : map.getValues()) {
            java.util.Iterator<com.unciv.logic.map.mapunit.MapUnit> units = tile.getUnits().iterator();
            while (units.hasNext()) {
                com.unciv.logic.map.mapunit.MapUnit unit = units.next();
                unit.setCurrentMovement((float) unit.getMaxMovement(false));
            }
        }
        invoke(s, "addPlayerIntros");
        gi.getGameParameters().setVictoryTypes(new ArrayList<>(gi.getRuleset().getVictories().keySet()));
        // Spectators have no starting units to trigger a sight refresh. Their
        // initial pre-unit refresh could not meet still-defeated civilizations;
        // settle native first contacts now, not during the save reload below.
        // This is deliberately AFTER pristine validation and all startup phases.
        for (Civilization civ : gi.getCivilizations())
            if (civ.isSpectator()) civ.getCache().updateViewableTiles(null);
        String payload = UncivFiles.Companion.gameInfoToString(gi, true, true);
        GameInfo reloaded = UncivFiles.Companion.gameInfoFromString(payload);
        JsonValue beforeReload = new JsonReader().parse(json().toJson(gi));
        JsonValue afterReload = new JsonReader().parse(json().toJson(reloaded));
        if (!sameJson(beforeReload, afterReload))
            throw new IllegalStateException("Native final save changed during roundtrip");
        // Both publishable artifacts come from the same successfully reloaded state.
        write(out.resolve("game.json"), json().toJson(reloaded));
        write(out.resolve("preview.json"), json().toJson(reloaded.asPreview()));
        write(out.resolve("save.txt"), UncivFiles.Companion.gameInfoToString(reloaded, true, true));
        write(out.resolve("preview.txt"), UncivFiles.Companion.gameInfoToString(reloaded.asPreview()));
        System.out.println("DUEL_STAGING_JSON={\"status\":\"finalized\",\"save\":\"game.json\",\"preview\":\"preview.json\"}");
    }

    public static void main(String[] args) {
        try {
            boolean stage = args.length == 3 && args[0].equals("stage");
            boolean finish = args.length == 4 && args[0].equals("finalize");
            if (!stage && !finish)
                throw new IllegalArgumentException("Usage: DuelStaging stage CONFIG OUTPUT_DIR | finalize STAGED_JSON CONFIG OUTPUT_DIR");
            UncivGame game = new UncivGame(true);
            UncivGame.Companion.setCurrent(game);
            game.setSettings(new GameSettings());
            RulesetCache.INSTANCE.loadRulesets(true, false);
            Path out = Paths.get(args[args.length - 1]);
            Files.createDirectories(out);
            JsonValue config = new JsonReader().parse(read(Paths.get(args[args.length - 2])));
            if (stage) stage(config, out);
            else finish(Paths.get(args[1]), config, out);
            System.exit(0);
        } catch (StageRejected rejected) {
            System.out.println("DUEL_STAGE_RETRY_JSON={\"reason\":\"missing_or_ambiguous_starts\"}");
            System.exit(2);
        } catch (Throwable t) {
            t.printStackTrace(System.err);
            System.exit(1);
        }
    }
}
