import com.unciv.UncivGame;
import com.unciv.models.metadata.GameSettings;
import com.unciv.models.ruleset.*;
import com.unciv.logic.files.UncivFiles;
import com.unciv.logic.GameInfo;
import com.unciv.logic.city.City;
import com.unciv.logic.civilization.Civilization;
import com.badlogic.gdx.utils.JsonReader;
import com.badlogic.gdx.utils.JsonValue;
import java.lang.reflect.Method;
import java.nio.file.*;
import java.util.*;

/** Isolated generated fixture only; no save/server writes or turn advancement. */
public class BuildingApiSmoke {
    static void check(boolean value, String message) { if (!value) throw new AssertionError(message); }
    static String expected(Building b) throws Exception {
        try {
            return (Boolean)b.getClass().getMethod("isWonder").invoke(b) ? "wonder"
                : (Boolean)b.getClass().getMethod("isNationalWonder").invoke(b) ? "nationalWonder" : "building";
        } catch (NoSuchMethodException modern) {
            String type = ((Enum<?>) b.getClass().getMethod("getType").invoke(b)).name();
            return type.equals("Wonder") ? "wonder" : type.equals("NationalWonder") ? "nationalWonder" : "building";
        }
    }
    public static void main(String[] args) throws Exception {
        var out = new java.io.PrintStream(new java.io.FileOutputStream(java.io.FileDescriptor.out), true);
        UncivGame game = new UncivGame(true);
        UncivGame.Companion.setCurrent(game); game.setSettings(new GameSettings());
        RulesetCache.INSTANCE.loadRulesets(true, false);
        GameInfo gi = UncivFiles.Companion.gameInfoFromString(Files.readString(Path.of(args[0])));
        Map<String, Integer> counts = new HashMap<>();
        for (Building b : gi.getRuleset().getBuildings().values()) {
            String want = expected(b);
            check(StatDaemon.buildingKind(b).equals(want), "native classification: "+b.getName());
            counts.put(want, counts.getOrDefault(want, 0) + 1);
        }
        check(counts.getOrDefault("wonder",0)>0 && counts.getOrDefault("nationalWonder",0)>0
            && counts.getOrDefault("building",0)>0, "missing native type coverage");
        Civilization civ = gi.getCivilizations().stream().filter(c->c.getCivName().equals("Rome")).findFirst().get();
        var units = civ.getUnits().getCivUnits().iterator();
        var settler = units.next();
        while (!settler.getName().equals("Settler") && units.hasNext()) settler = units.next();
        check(settler.getName().equals("Settler"), "fixture has no settler");
        City city = null;
        for (Method method : Civilization.class.getMethods()) {
            if (!method.getName().equals("addCity")) continue;
            if (method.getParameterCount()==2) city=(City)method.invoke(civ,settler.getTile().getPosition(),settler);
            if (method.getParameterCount()==1) city=(City)method.invoke(civ,settler.getTile().getPosition());
        }
        check(city!=null,"native city creation");
        civ.updateStatsForNextTurn();
        Method catalog = StatDaemon.class.getDeclaredMethod("productionCatalog", City.class); catalog.setAccessible(true);
        JsonValue rows = new JsonReader().parse((String)catalog.invoke(null,city));
        check(rows.isArray() && rows.size>0,"production catalog unavailable");
        int buildings=0;
        for (JsonValue row : rows) {
            Building b=gi.getRuleset().getBuildings().get(row.getString("name"));
            if (b!=null) { buildings++; check(row.getString("kind").equals(expected(b)),"catalog kind mismatch"); }
        }
        check(buildings>0,"no buildings in catalog");
        Method dump=StatDaemon.class.getDeclaredMethod("dump", GameInfo.class, boolean.class); dump.setAccessible(true);
        Method details=StatDaemon.class.getDeclaredMethod("dumpDetails", GameInfo.class); details.setAccessible(true);
        String core=(String)dump.invoke(null,gi,true), full=(String)dump.invoke(null,gi,false);
        String deferred=(String)details.invoke(null,gi);
        new JsonReader().parse(core.substring(core.indexOf('=')+1));
        new JsonReader().parse(full.substring(full.indexOf('=')+1));
        new JsonReader().parse(deferred.substring(deferred.indexOf('=')+1));
        check(core.contains("\"buildingDetails\":[{"),"built-building coverage absent");
        out.println("BUILDING_API_SMOKE_OK counts="+counts+" catalogBuildings="+buildings+" core/full/details=valid");
        System.exit(0);
    }
}
