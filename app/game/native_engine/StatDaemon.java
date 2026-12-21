import com.unciv.UncivGame;
import com.unciv.models.metadata.GameSettings;
import com.unciv.models.ruleset.RulesetCache;
import com.unciv.models.ruleset.tile.ResourceType;
import com.unciv.models.ruleset.tile.TileResource;
import com.unciv.logic.files.UncivFiles;
import com.unciv.logic.GameInfo;
import com.unciv.logic.civilization.Civilization;
import com.unciv.logic.city.City;
import com.unciv.logic.city.GreatPersonPointsBreakdown;
import com.unciv.models.Counter;
import com.unciv.models.ruleset.Specialist;
import com.unciv.models.stats.Stat;
import java.util.Map;
import java.util.TreeSet;
import com.unciv.logic.battle.CityCombatant;
import com.unciv.models.stats.Stats;
import com.unciv.models.ruleset.Building;
import com.unciv.models.ruleset.IConstruction;
import com.unciv.models.ruleset.INonPerpetualConstruction;
import com.unciv.models.ruleset.RejectionReason;
import com.unciv.models.ruleset.PerpetualConstruction;
import java.util.HashSet;
import java.io.BufferedReader;
import java.io.FileDescriptor;
import java.io.FileOutputStream;
import java.io.InputStreamReader;
import java.io.PrintStream;
import java.nio.file.*;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

/**
 * Warm headless stat engine. Loads the ruleset + JVM once and stays resident so JIT
 * warms up (cold call ~5s, warm ~1.6s). For each save path on stdin it prints one
 * "STATS_JSON=" line with, per civ: per-turn income + happiness (the world-screen top
 * bar), turns to next social policy, net strategic-resource amounts, and per-city
 * growth/starvation/production turns + defensive strength — all straight from the
 * native engine, so the numbers match the game exactly.
 *
 * Protocol (line-based over a raw fd-1 stream so Unciv's buffered System.out wrapper
 * can't swallow it): "DAEMON_READY" once ready; then "STATS_JSON={...}" or
 * "STATS_ERROR=<msg>" per input line. "__STAGED__\t<path>" emits STATS_CORE then
 * STATS_DETAILS from one GameInfo, or STATS_ERROR; a blank line / "__QUIT__" shuts it down.
 */
public class StatDaemon {
    private static List<String> strategicResources = null;  // ruleset is loaded once

    // Rankings screen columns (Unciv RankingType), in display order.
    private static final String[] RANKING_TYPES = {
        "Score", "Population", "Growth", "Production", "Gold",
        "Territory", "Force", "Happiness", "Technologies", "Culture",
    };

    public static void main(String[] args) throws Exception {
        // Protocol channel: raw autoflush stream on fd 1 (Unciv replaces System.out
        // with a buffered wrapper whose flush() doesn't reliably reach fd 1 while the
        // JVM stays alive, so plain println would never reach the parent).
        PrintStream out = new PrintStream(new FileOutputStream(FileDescriptor.out), true, "UTF-8");

        UncivGame game = new UncivGame(true);
        UncivGame.Companion.setCurrent(game);
        game.setSettings(new GameSettings());
        RulesetCache.INSTANCE.loadRulesets(true, false);

        out.println("DAEMON_READY");

        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        String path;
        while ((path = in.readLine()) != null) {
            path = path.trim();
            if (path.isEmpty() || path.equals("__QUIT__")) break;
            try {
                exportSnapshot(path, out);
            } catch (Throwable t) {
                out.println("STATS_ERROR=" + String.valueOf(t.getMessage()).replace("\n", " "));
            }
        }
        System.exit(0);
    }

    /** This frame (and its single GameInfo) dies before stdin waits again. */
    private static void exportSnapshot(String path, PrintStream out) throws Exception {
        boolean staged = path.startsWith("__STAGED__\t");
        if (staged) path = path.substring("__STAGED__\t".length());
        String save = new String(Files.readAllBytes(Paths.get(path)), StandardCharsets.UTF_8);
        GameInfo gi = UncivFiles.Companion.gameInfoFromString(save);
        if (staged) {
            out.println(dump(gi, true).replaceFirst("STATS_JSON=", "STATS_CORE="));
            out.println(dumpDetails(gi));
        } else out.println(dump(gi, false));
    }

    /** Native sight after gameInfoFromString initializes all unit/civ transients.
     * Includes promotions, LOS, borders, allied city states and engine-version rules.
     * Stable ordering makes cached artifacts deterministic. No game turn is advanced.
     */
    public static void appendVision(StringBuilder sb, Civilization civ) {
        List<String> positions = new ArrayList<>();
        for (var tile : civ.getViewableTiles())
            positions.add(tile.getPosition().getX() + "," + tile.getPosition().getY());
        java.util.Collections.sort(positions);
        sb.append("\"visibleTiles\":[");
        boolean first = true;
        for (String position : positions) {
            if (!first) sb.append(",");
            first = false;
            sb.append("\"").append(position).append("\"");
        }
        sb.append("]");
    }

    private static List<String> getStrategicResources(GameInfo gi) {
        if (strategicResources == null) {
            List<String> names = new ArrayList<>();
            for (TileResource r : gi.getRuleset().getTileResources().values())
                // Real map resources only: RekMOD also has Strategic-typed bookkeeping
                // "resources" (Policies, Factories, Ideology, Great Works, Trade Route)
                // with no terrain — those aren't the Horses/Iron/... bar the UI wants.
                if (r.getResourceType() == ResourceType.Strategic
                        && !r.getTerrainsCanBeFoundOn().isEmpty())
                    names.add(r.getName());
            strategicResources = names;
        }
        return strategicResources;
    }

    // Unit state is independent of economy: barbarians have no economy row but
    // must use the same native embarkation rule (including water-walking uniques).
    static void appendEmbarkedUnits(StringBuilder sb, GameInfo gi) {
        sb.append("\"__embarkedUnits__\":{");
        boolean firstCiv = true;
        for (Civilization civ : gi.getCivilizations()) {
            if (civ.isSpectator()) continue;
            if (!firstCiv) sb.append(",");
            firstCiv = false;
            sb.append("\"").append(esc(civ.getCivName())).append("\":[");
            boolean firstUnit = true;
            java.util.Iterator<com.unciv.logic.map.mapunit.MapUnit> units =
                civ.getUnits().getCivUnits().iterator();
            while (units.hasNext()) {
                com.unciv.logic.map.mapunit.MapUnit unit = units.next();
                if (!unit.isEmbarked()) continue;
                if (!firstUnit) sb.append(",");
                firstUnit = false;
                // Name distinguishes a land civilian from a naval escort on the
                // same tile; owner+position alone incorrectly marks both embarked.
                sb.append("{\"x\":").append((int) unit.getTile().getPosition().getX())
                  .append(",\"y\":").append((int) unit.getTile().getPosition().getY())
                  .append(",\"name\":\"").append(esc(unit.getName())).append("\"}");
            }
            sb.append("]");
        }
        sb.append("}");
    }

    private static String dump(GameInfo gi, boolean core) {
        List<String> strategic = getStrategicResources(gi);
        StringBuilder sb = new StringBuilder("STATS_JSON={");
        boolean first = true;
        for (Civilization civ : gi.getCivilizations()) {
            String name = civ.getCivName();
            try {
                if (civ.isBarbarian() || civ.isSpectator()) continue;
                civ.updateStatsForNextTurn();
                Stats s = civ.getStats().getStatsForNextTurn();

                if (!first) sb.append(",");
                first = false;
                sb.append("\"").append(esc(name)).append("\":{")
                  .append("\"gold\":").append(Math.round(s.getGold())).append(",")
                  .append("\"science\":").append(Math.round(s.getScience())).append(",")
                  .append("\"culture\":").append(Math.round(s.getCulture())).append(",")
                  .append("\"faith\":").append(Math.round(s.getFaith())).append(",")
                  .append("\"happiness\":").append(civ.getHappiness()).append(",")
                  .append("\"prophetFaithCost\":").append(civ.getReligionManager().faithForNextGreatProphet()).append(",")
                  .append("\"policyTurns\":").append(policyTurns(civ, s.getCulture())).append(",");

                appendVision(sb, civ);
                sb.append(",");

                // Net available strategic resources (produced - consumed + traded).
                sb.append("\"resources\":{");
                boolean rf = true;
                for (String r : strategic) {
                    if (!rf) sb.append(",");
                    rf = false;
                    sb.append("\"").append(esc(r)).append("\":").append(civ.getResourceAmount(r));
                }
                sb.append("},");

                // Per-city plate numbers, keyed by "x,y" (matches the save's location).
                sb.append("\"cities\":{");
                boolean cf = true;
                for (City c : civ.getCities()) {
                    if (!cf) sb.append(",");
                    cf = false;
                    appendCity(sb, c, core);
                }
                sb.append("},");

                if (!core) {
                // Turns to research each not-yet-researched tech (native turnsToTech,
                // which accounts for already-accumulated research + cost modifiers).
                sb.append("\"techTurns\":{");
                boolean tf = true;
                for (String tech : gi.getRuleset().getTechnologies().keySet()) {
                    if (civ.getTech().isResearched(tech)) continue;
                    if (!tf) sb.append(",");
                    tf = false;
                    sb.append("\"").append(esc(tech)).append("\":")
                      .append(parseTurns(civ.getTech().turnsToTech(tech)));
                }
                sb.append("},");

                }
                // Owner era (drives era-variant improvement/city/embark textures).
                sb.append("\"era\":\"").append(esc(civ.getEra().getName())).append("\",");

                // Rankings screen: each stat's value (Unciv getStatForRanking), alive
                // flag (defeated civs show at the bottom with no value), and major flag
                // (the rankings screen lists only major civs, not city-states).
                sb.append("\"major\":").append(civ.isMajorCiv()).append(",");
                sb.append("\"alive\":").append(!civ.isDefeated());
                if (!core) {
                sb.append(",");
                sb.append("\"ranking\":{");
                boolean rkf = true;
                for (String rt : RANKING_TYPES) {
                    if (!rkf) sb.append(",");
                    rkf = false;
                    int rv;
                    try {
                        rv = civ.getStatForRanking(
                            com.unciv.ui.screens.victoryscreen.RankingType.valueOf(rt));
                    } catch (Throwable e) { rv = 0; }
                    sb.append("\"").append(rt).append("\":").append(rv);
                }
                sb.append("}");
                }
                sb.append("}");
            } catch (Throwable t) {
                // Leave this civ out; the caller falls back for it.
            }
        }

        if (!first) sb.append(",");
        appendEmbarkedUnits(sb, gi);

        // Per-tile real yield for owned tiles: the exact stats the owning city gets
        // from the tile (base + city/policy/religion/wonder bonuses), keyed by "x,y".
        // Neutral tiles are omitted (the frontend shows their base yield).
        sb.append(",\"__tileYields__\":{");
        boolean tyf = true;
        for (com.unciv.logic.map.tile.Tile t : gi.getTileMap().getTileList()) {
            City oc = t.getOwningCity();
            if (oc == null) continue;
            Stats s;
            try { s = t.getStats().getTileStats(oc, oc.getCiv()); }
            catch (Throwable e) { continue; }
            if (!tyf) sb.append(",");
            tyf = false;
            sb.append("\"").append(t.getPosition().getX()).append(",")
              .append(t.getPosition().getY()).append("\":{")
              .append("\"food\":").append(Math.round(s.getFood())).append(",")
              .append("\"production\":").append(Math.round(s.getProduction())).append(",")
              .append("\"gold\":").append(Math.round(s.getGold())).append(",")
              .append("\"science\":").append(Math.round(s.getScience())).append(",")
              .append("\"culture\":").append(Math.round(s.getCulture())).append(",")
              .append("\"faith\":").append(Math.round(s.getFaith())).append(",")
              .append("\"happiness\":").append(Math.round(s.getHappiness())).append("}");
        }
        sb.append("}");

        // Same owning-city calculation with only the resource removed. Used by
        // replay perspectives that have not researched the resource reveal tech.
        // Restore even on failure; never mutate the loaded game permanently.
        sb.append(",\"__tileYieldsWithoutResource__\":{");
        boolean nrf = true;
        for (com.unciv.logic.map.tile.Tile t : gi.getTileMap().getTileList()) {
            City oc = t.getOwningCity();
            String resource = t.getResource();
            if (oc == null || resource == null) continue;
            Stats s;
            try {
                t.setTileResource((String) null, true);
                s = t.getStats().getTileStats(oc, oc.getCiv());
            } catch (Throwable e) { continue; }
            finally { t.setTileResource(resource, true); }
            if (!nrf) sb.append(",");
            nrf = false;
            sb.append("\"").append(t.getPosition().getX()).append(",")
              .append(t.getPosition().getY()).append("\":{")
              .append("\"food\":").append(Math.round(s.getFood())).append(",")
              .append("\"production\":").append(Math.round(s.getProduction())).append(",")
              .append("\"gold\":").append(Math.round(s.getGold())).append(",")
              .append("\"science\":").append(Math.round(s.getScience())).append(",")
              .append("\"culture\":").append(Math.round(s.getCulture())).append(",")
              .append("\"faith\":").append(Math.round(s.getFaith())).append(",")
              .append("\"happiness\":").append(Math.round(s.getHappiness())).append("}");
        }
        sb.append("}");

        sb.append("}");
        return sb.toString();
    }

    private static String dumpDetails(GameInfo gi) {
        StringBuilder sb = new StringBuilder("STATS_DETAILS={");
        boolean first = true;
        for (Civilization civ : gi.getCivilizations()) {
            if (civ.isBarbarian() || civ.isSpectator()) continue;
            if (!first) sb.append(",");
            first = false;
            sb.append("\"").append(esc(civ.getCivName())).append("\":{\"cities\":{");
            boolean cf = true;
            for (City c : civ.getCities()) {
                if (!cf) sb.append(",");
                cf = false;
                sb.append("\"").append(Math.round(c.getLocation().getX())).append(",")
                  .append(Math.round(c.getLocation().getY())).append("\":{");
                sb.append("\"productionCatalog\":").append(productionCatalog(c));
                sb.append(",\"specialistDetails\":").append(specialistDetails(c));
                sb.append(",\"greatPeople\":").append(greatPeople(c));
                sb.append(",\"borderExpansion\":").append(borderExpansion(c));
                sb.append(",\"religionDetails\":").append(religionDetails(c));
                sb.append("}");
            }
            sb.append("},\"techTurns\":{");
            boolean tf = true;
            for (String tech : gi.getRuleset().getTechnologies().keySet()) {
                if (civ.getTech().isResearched(tech)) continue;
                if (!tf) sb.append(",");
                tf = false;
                sb.append("\"").append(esc(tech)).append("\":")
                  .append(parseTurns(civ.getTech().turnsToTech(tech)));
            }
            sb.append("},\"ranking\":{");
            boolean rf = true;
            for (String rt : RANKING_TYPES) {
                if (!rf) sb.append(",");
                rf = false;
                int rv;
                try { rv = civ.getStatForRanking(
                    com.unciv.ui.screens.victoryscreen.RankingType.valueOf(rt)); }
                catch (Throwable e) { rv = 0; }
                sb.append("\"").append(rt).append("\":").append(rv);
            }
            sb.append("}}");
        }
        return sb.append("}").toString();
    }

    private static void appendCity(StringBuilder sb, City c, boolean core) {
        int x = Math.round(c.getLocation().getX());
        int y = Math.round(c.getLocation().getY());
        Integer grow = c.getPopulation().getNumTurnsToNewPopulation();
        Integer starve = c.getPopulation().getNumTurnsToStarvation();
        int production = -1;
        String cur = c.getCityConstructions().currentConstructionName();
        if (cur != null && !cur.isEmpty()) {
            try { production = c.getCityConstructions().turnsToConstruction(cur, true); }
            catch (Throwable t) { production = -1; }
        }
        int strength;
        try { strength = new CityCombatant(c).getDefendingStrength(null); }
        catch (Throwable t) { strength = -1; }
        // Current / max HP (max varies with buildings & era) — the viewer draws a
        // health bar only when health < maxHealth. Both come from the ICombatant
        // interface (City has no getMaxHealth()).
        int health = -1, maxHealth = -1;
        try {
            CityCombatant cc = new CityCombatant(c);
            health = cc.getHealth();
            maxHealth = cc.getMaxHealth();
        } catch (Throwable t) { health = -1; maxHealth = -1; }
        sb.append("\"").append(x).append(",").append(y).append("\":{")
          .append("\"growth\":").append(grow == null ? -1 : grow).append(",")
          .append("\"starve\":").append(starve == null ? -1 : starve).append(",")
          .append("\"production\":").append(production).append(",")
          .append("\"strength\":").append(strength).append(",")
          .append("\"health\":").append(health).append(",")
          .append("\"maxHealth\":").append(maxHealth)
          .append(",\"id\":\"").append(esc(c.getId())).append("\"");
        appendCityScreen(sb, c);
        if (!core) {
        sb.append(",\"productionCatalog\":").append(productionCatalog(c));
        sb.append(",\"specialistDetails\":").append(specialistDetails(c));
        sb.append(",\"greatPeople\":").append(greatPeople(c));
        sb.append(",\"borderExpansion\":").append(borderExpansion(c));
        sb.append(",\"religionDetails\":").append(religionDetails(c));
        }
        try { sb.append(",\"religion\":").append(jsonString(c.getReligion().getMajorityReligionName())); }
        catch (Throwable unavailable) { sb.append(",\"religion\":null"); }
        sb.append("}");
    }

    /** Exact read-only CityStatsTable / CityScreen expansion projection. Choosing a
     * tile only ranks candidates; it does not claim one, consume culture or advance RNG. */
    private static String borderExpansion(City c) {
        try {
            var expansion = c.getExpansion();
            int stored = expansion.getCultureStored();
            int threshold = expansion.getCultureToNextTile();
            float rate = c.getCityStats().getCurrentCityStats().getCulture();
            if (!Float.isFinite(rate)) return "null";
            boolean choosable = expansion.getChoosableTiles().iterator().hasNext();
            // Kotlin CityStatsTable uses Int / Float and clamps at one, even if ready.
            Integer turns = rate > 0 && choosable
                ? Math.max(1, (int) Math.ceil((threshold - stored) / rate)) : null;
            var tile = expansion.chooseNewTileToOwn();
            return "{\"storedCulture\":" + stored + ",\"culturePerTurn\":" + rate
                + ",\"cultureToNextTile\":" + threshold + ",\"turns\":" + turns
                + ",\"hasChoosableTiles\":" + choosable + ",\"nextTile\":"
                + (tile == null ? "null" : "{\"x\":" + Math.round(tile.getPosition().getX())
                    + ",\"y\":" + Math.round(tile.getPosition().getY()) + "}") + "}";
        } catch (Throwable unavailable) { return "null"; }
    }

    private static String jsonString(String value) {
        return value == null ? "null" : "\"" + esc(value) + "\"";
    }

    private static String religionIdentity(com.unciv.models.Religion religion) {
        return religion == null ? "null" : "{\"name\":" + jsonString(religion.getName())
            + ",\"displayName\":" + jsonString(religion.getReligionDisplayName())
            + ",\"iconName\":" + jsonString(religion.getIconName()) + "}";
    }

    /** CityReligionInfoTable: followers (native order, descending count) and incoming
     * per-turn pressure. Accumulated pressure is separate, never a majority heuristic. */
    private static String religionDetails(City c) {
        try {
            var manager = c.getReligion();
            var followers = manager.getNumberOfFollowers();
            var pressures = manager.getPressures();
            var incoming = manager.getPressuresFromSurroundingCities();
            var religions = c.getCiv().getGameInfo().getReligions();
            List<String> names = new ArrayList<>(followers.keySet());
            names.sort((a, b) -> Integer.compare(followers.get(b), followers.get(a)));
            StringBuilder sb = new StringBuilder("{\"enabled\":")
                .append(c.getCiv().getGameInfo().isReligionEnabled())
                .append(",\"majority\":").append(religionIdentity(manager.getMajorityReligion()))
                .append(",\"holyCityOf\":").append(religionIdentity(religions.get(manager.getReligionThisIsTheHolyCityOf())))
                .append(",\"blockedHolyCity\":").append(manager.isBlockedHolyCity())
                .append(",\"religions\":[");
            boolean first = true;
            for (String name : names) {
                var religion = religions.get(name);
                if (religion == null) return "null"; // Incomplete ruleset, not invented metadata.
                if (!first) sb.append(","); first = false;
                String identity = religionIdentity(religion);
                sb.append(identity, 0, identity.length()-1)
                    .append(",\"followers\":").append(followers.get(name))
                    .append(",\"pressure\":").append(pressures.get(name))
                    .append(",\"pressurePerTurn\":").append(incoming.get(name))
                    .append(",\"hasPressure\":").append(incoming.containsKey(name)).append("}");
            }
            return sb.append("]}").toString();
        } catch (Throwable unavailable) { return "null"; }
    }

    /** Native SpecialistAllocationTable values: city-wide slots and modified per-person
     * yields, NOT guessed per-building occupancy or final city-percent-multiplied yields. */
    private static String specialistDetails(City c) {
        try {
            Counter<String> slots = c.getPopulation().getMaxSpecialists();
            Counter<String> assigned = c.getPopulation().getNewSpecialists();
            TreeSet<String> names = new TreeSet<>(slots.keySet());
            names.addAll(assigned.keySet());
            StringBuilder result = new StringBuilder("[");
            boolean first = true;
            for (String name : names) {
                Specialist specialist = c.getRuleset().getSpecialists().get(name);
                if (specialist == null) continue; // same native missing-mod behavior
                if (!first) result.append(",");
                first = false;
                String yields = "null";
                try {
                    Stats stats = c.getCityStats().getStatsOfSpecialist(name);
                    StringBuilder values = new StringBuilder("{");
                    boolean vf = true;
                    for (Stat stat : Stat.values()) {
                        float value = stats.get(stat);
                        if (value == 0) continue;
                        if (!Float.isFinite(value)) throw new IllegalStateException("non-finite stat");
                        if (!vf) values.append(",");
                        vf = false;
                        values.append("\"").append(stat.name()).append("\":").append(value);
                    }
                    yields = values.append("}").toString();
                } catch (Throwable unavailable) { /* unavailable is not zero */ }
                result.append("{\"name\":\"").append(esc(name)).append("\",\"assigned\":")
                    .append(assigned.get(name)).append(",\"slots\":").append(slots.get(name))
                    .append(",\"color\":").append(specialist.getColor().toString())
                    .append(",\"yields\":").append(yields)
                    .append(",\"greatPersonPoints\":").append(counterJson(specialist.getGreatPersonPoints())).append("}");
            }
            return result.append("]").toString();
        } catch (Throwable unavailable) { return "null"; }
    }

    private static String counterJson(Counter<String> counter) {
        StringBuilder result = new StringBuilder("{");
        boolean first = true;
        for (String name : new TreeSet<>(counter.keySet())) {
            if (!first) result.append(",");
            first = false;
            result.append("\"").append(esc(name)).append("\":").append(counter.get(name));
        }
        return result.append("}").toString();
    }

    /** Official engines pool points empire-wide. Custom engine owns the decision,
     * including CivWideGreatPersonPoints exceptions; never infer it from unit names.
     * Only absence of the custom API means official semantics; invocation failure
     * remains unavailable rather than incorrectly claiming civilization scope. */
    private static boolean usesCityPoints(City c, String name) throws Exception {
        Object manager = c.getCiv().getGreatPeople();
        try {
            return (Boolean) manager.getClass().getMethod("usesCityPoints", String.class).invoke(manager, name);
        } catch (NoSuchMethodException officialEngine) { return false; }
    }

    @SuppressWarnings("unchecked")
    private static Counter<String> cityPoints(City c) throws Exception {
        return (Counter<String>) c.getClass().getMethod("getStoredGreatPersonPoints").invoke(c);
    }

    private static String greatPeople(City c) {
        try {
            GreatPersonPointsBreakdown breakdown = new GreatPersonPointsBreakdown(c);
            Counter<String> rates = breakdown.sum();
            TreeSet<String> names = new TreeSet<>(breakdown.getAllNames());
            // Preserve accumulated progress even after a specialist is unassigned.
            names.addAll(c.getCiv().getGreatPeople().getGreatPersonPointsCounter().keySet());
            try { names.addAll(cityPoints(c).keySet()); }
            catch (NoSuchMethodException officialEngine) { /* no city pool */ }
            StringBuilder result = new StringBuilder("[");
            boolean first = true;
            for (String name : names) {
                if (!c.getRuleset().getUnits().containsKey(name)) continue;
                Boolean cityScope = null;
                Integer points = null, threshold = null;
                try {
                    cityScope = usesCityPoints(c, name);
                    points = (cityScope ? cityPoints(c) : c.getCiv().getGreatPeople().getGreatPersonPointsCounter()).get(name);
                } catch (Throwable unavailable) { /* unknown scope/progress */ }
                try { threshold = c.getCiv().getGreatPeople().getPointsRequiredForGreatPerson(name); }
                catch (Throwable unavailable) { /* unknown threshold */ }
                // A city must not inherit another pool's zero-income row.
                if (!breakdown.getAllNames().contains(name) && points != null && points == 0) continue;
                if (!first) result.append(",");
                first = false;
                result.append("{\"name\":\"").append(esc(name)).append("\",\"points\":").append(points)
                    .append(",\"rate\":").append(rates.get(name)).append(",\"threshold\":").append(threshold)
                    .append(",\"scope\":").append(cityScope == null ? "null" : cityScope ? "\"city\"" : "\"civilization\"")
                    .append(",\"sources\":[");
                boolean sf = true;
                for (int kind = 0; kind < 2; kind++) {
                    List<GreatPersonPointsBreakdown.Entry> entries = kind == 0 ? breakdown.getBasePoints() : breakdown.getPercentBonuses();
                    for (GreatPersonPointsBreakdown.Entry entry : entries) {
                        if (!entry.getCounter().containsKey(name)) continue;
                        if (!sf) result.append(",");
                        sf = false;
                        result.append("{\"source\":\"").append(esc(entry.getSource())).append("\",\"kind\":\"")
                            .append(kind == 0 ? "base" : "percent").append("\",\"value\":").append(entry.getCounter().get(name)).append("}");
                    }
                }
                result.append("]}");
            }
            return result.append("]").toString();
        } catch (Throwable unavailable) { return "null"; }
    }

    /** Exact native costs, never a speculative cumulative queue ETA. */
    private static void appendCityScreen(StringBuilder sb, City c) {
        sb.append(",\"productionQueue\":[");
        HashSet<String> seen = new HashSet<>();
        boolean first = true;
        for (String name : c.getCityConstructions().getConstructionQueue()) {
            boolean active = first;
            if (!first) sb.append(",");
            first = false;
            // Unknown mod items must not get invented costs or classifications.
            boolean finite = c.getRuleset().getBuildings().containsKey(name)
                || c.getRuleset().getUnits().containsKey(name);
            boolean perpetual = PerpetualConstruction.Companion.isNamePerpetual(name);
            Integer cost = null, turns = null;
            int work = seen.add(name) ? c.getCityConstructions().getWorkDone(name) : 0;
            if (finite) {
                try {
                    cost = c.getCityConstructions().getRemainingWork(name, false);
                    if (active) {
                        int eta = c.getCityConstructions().turnsToConstruction(name, true);
                        if (eta >= 0 && eta < Integer.MAX_VALUE) turns = eta;
                    }
                } catch (Throwable ignored) { /* unavailable, not zero */ }
            }
            sb.append("{\"name\":\"").append(esc(name)).append("\",\"workDone\":")
              .append(finite ? Integer.toString(work) : "null")
              .append(",\"cost\":").append(cost)
              .append(",\"turns\":").append(turns)
              .append(",\"isPerpetual\":").append(finite ? "false" : perpetual ? "true" : "null").append("}");
        }
        sb.append("],\"buildingDetails\":[");
        first = true;
        for (Building b : c.getRuleset().getBuildings().values()) {
            String name = b.getName();
            if (!c.getCityConstructions().isBuilt(name)) continue;
            if (!first) sb.append(",");
            first = false;
            sb.append("{\"name\":\"").append(esc(name)).append("\",\"isWonder\":")
              .append(b == null ? "null" : Boolean.toString(buildingKind(b).equals("wonder")))
              .append(",\"isNationalWonder\":")
              .append(b == null ? "null" : Boolean.toString(buildingKind(b).equals("nationalWonder")))
              .append(",\"isCapital\":")
              .append(b == null ? "null" : Boolean.toString(b.getUniques().contains("Indicates the capital city")))
              .append("}");
        }
        sb.append("]");
    }

    /** Exact native classification across legacy boolean and current enum APIs.
     * Never infer wonders from names/uniques or silently classify unknown API as
     * ordinary buildings. A new unsupported engine remains unavailable.
     */
    static String buildingKind(Building building) {
        try {
            try {
                Object type = building.getClass().getMethod("getType").invoke(building);
                if (!(type instanceof Enum<?>))
                    throw new IllegalStateException("Unsupported native building type");
                switch (((Enum<?>) type).name()) {
                    case "Wonder": return "wonder";
                    case "NationalWonder": return "nationalWonder";
                    case "Building":
                    case "InternationalProject": return "building";
                    default: throw new IllegalStateException("Unsupported native building type");
                }
            } catch (NoSuchMethodException legacy) {
                boolean wonder = (Boolean) building.getClass().getMethod("isWonder").invoke(building);
                boolean national = (Boolean) building.getClass().getMethod("isNationalWonder").invoke(building);
                return wonder ? "wonder" : national ? "nationalWonder" : "building";
            }
        } catch (ReflectiveOperationException error) {
            throw new IllegalStateException("Native building classification unavailable", error);
        }
    }

    /** Native city-screen selection list, not the entire ruleset or a simulated queue.
     * Build into a separate buffer: unsupported displayability must yield null,
     * never a partial list or damaged enclosing city/civilization JSON.
     */
    private static String productionCatalog(City c) {
        try {
            List<String> queue = new ArrayList<>(c.getCityConstructions().getConstructionQueue());
            List<IConstruction> entries = new ArrayList<>();
            entries.addAll(c.getRuleset().getUnits().values());
            entries.addAll(c.getRuleset().getBuildings().values());
            entries.addAll(PerpetualConstruction.Companion.getPerpetualConstructionsMap().values());
            StringBuilder result = new StringBuilder("[");
            boolean first = true;
            for (IConstruction entry : entries) {
                if (!entry.shouldBeDisplayed(c.getCityConstructions(), queue)) continue;
                if (!first) result.append(",");
                first = false;
                boolean perpetual = entry instanceof PerpetualConstruction;
                String kind = perpetual ? "project" : "unit";
                if (entry instanceof Building) {
                    Building b = (Building) entry;
                    kind = buildingKind(b);
                }
                Integer cost = null, turns = null;
                Boolean buildable = null;
                String reasons = null;
                try { buildable = entry.isBuildable(c.getCityConstructions()); }
                catch (Throwable ignored) { /* unavailable, not false */ }
                if (entry instanceof INonPerpetualConstruction) {
                    INonPerpetualConstruction finite = (INonPerpetualConstruction) entry;
                    try { int value = finite.getProductionCost(c.getCiv(), c); if (value >= 0) cost = value; }
                    catch (Throwable ignored) { /* unavailable, not zero */ }
                    try {
                        // Same as native getConstructionButtonDTOs: another copy
                        // of an already queued unit cannot reuse stored work.
                        boolean stored = entry instanceof Building || !queue.contains(entry.getName());
                        int eta = c.getCityConstructions().turnsToConstruction(entry.getName(), stored);
                        if (eta >= 0 && eta < Integer.MAX_VALUE) turns = eta;
                    } catch (Throwable ignored) { /* unavailable / infinite */ }
                    try {
                        StringBuilder rs = new StringBuilder("[");
                        java.util.Iterator<RejectionReason> it = finite.getRejectionReasons(c.getCityConstructions(), queue).iterator();
                        boolean rf = true;
                        while (it.hasNext()) {
                            RejectionReason reason = it.next();
                            if (!rf) rs.append(",");
                            rf = false;
                            rs.append("\"").append(esc(reason.getErrorMessage())).append("\"");
                        }
                        reasons = rs.append("]").toString();
                    } catch (Throwable ignored) { /* unknown constraints, not [] */ }
                }
                // PerpetualConstruction has no rejection-reason API. Keep null;
                // its native isBuildable/shouldBeDisplayed still apply.
                result.append("{\"name\":\"").append(esc(entry.getName()))
                      .append("\",\"kind\":\"").append(kind)
                      .append("\",\"cost\":").append(cost)
                      .append(",\"turns\":").append(turns)
                      .append(",\"isPerpetual\":").append(perpetual)
                      .append(",\"buildable\":").append(buildable)
                      .append(",\"rejectionReasons\":").append(reasons).append("}");
            }
            return result.append("]").toString();
        } catch (Throwable unavailable) { return "null"; }
    }

    /** Leading integer of a turnsToTech() string ("2", "∞", …); -1 if none. */
    private static int parseTurns(String s) {
        if (s == null) return -1;
        StringBuilder d = new StringBuilder();
        for (int i = 0; i < s.length(); i++) {
            char ch = s.charAt(i);
            if (ch >= '0' && ch <= '9') d.append(ch);
            else if (d.length() > 0) break;
        }
        if (d.length() == 0) return -1;  // "∞" or non-numeric
        try { return Integer.parseInt(d.toString()); } catch (Exception e) { return -1; }
    }

    /** Turns until the next social policy: -1 = ready now ("!"), -2 = no culture income. */
    private static int policyTurns(Civilization civ, float culturePerTurn) {
        int stored = civ.getPolicies().getStoredCulture();
        int needed = civ.getPolicies().getCultureNeededForNextPolicy();
        if (stored >= needed) return -1;
        if (culturePerTurn <= 0) return -2;
        return (int) Math.ceil((needed - stored) / culturePerTurn);
    }

    private static String esc(String s) {
        StringBuilder out = new StringBuilder();
        for (int i = 0; i < s.length(); i++) {
            char ch = s.charAt(i);
            if (ch == '\\' || ch == '"') out.append('\\').append(ch);
            else if (ch < 0x20) out.append(String.format("\\u%04x", (int) ch));
            else out.append(ch);
        }
        return out.toString();
    }
}
