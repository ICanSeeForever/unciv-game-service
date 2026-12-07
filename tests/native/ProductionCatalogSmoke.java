import com.badlogic.gdx.utils.JsonReader;
import com.badlogic.gdx.utils.JsonValue;
import com.unciv.UncivGame;
import com.unciv.models.metadata.GameSettings;
import com.unciv.models.ruleset.*;
import com.unciv.logic.files.UncivFiles;
import com.unciv.logic.GameInfo;
import com.unciv.logic.city.City;
import com.unciv.logic.civilization.Civilization;
import java.nio.file.*;
import java.lang.reflect.Method;
import java.util.*;

/** Offline real-JAR smoke: compile with StatDaemon, run with an encoded save path.
 * Does not write saves, change runtime classes, or publish multiplayer turns. */
public class ProductionCatalogSmoke {
    static void check(boolean ok, String message) { if (!ok) throw new AssertionError(message); }
    public static void main(String[] args) throws Exception {
        java.io.PrintStream out = new java.io.PrintStream(new java.io.FileOutputStream(java.io.FileDescriptor.out), true);
        UncivGame game = new UncivGame(true);
        UncivGame.Companion.setCurrent(game);
        game.setSettings(new GameSettings());
        RulesetCache.INSTANCE.loadRulesets(true, false);
        GameInfo gi = UncivFiles.Companion.gameInfoFromString(Files.readString(Path.of(args[0])));
        Method catalog = StatDaemon.class.getDeclaredMethod("productionCatalog", City.class);
        catalog.setAccessible(true);
        Method escape = StatDaemon.class.getDeclaredMethod("esc", String.class);
        escape.setAccessible(true);
        String control = "quotes\"\\\n\r\t\u0001";
        check(new JsonReader().parse("\"" + escape.invoke(null, control) + "\"").asString().equals(control), "JSON escaping");
        int cities = 0, entries = 0, blocked = 0, projects = 0, hidden = 0;
        for (Civilization civ : gi.getCivilizations()) {
            if (civ.isBarbarian() || civ.isSpectator()) continue;
            civ.updateStatsForNextTurn();
            for (City city : civ.getCities()) {
                cities++;
                List<String> queue = new ArrayList<>(city.getCityConstructions().getConstructionQueue());
                JsonValue rows = new JsonReader().parse((String) catalog.invoke(null, city));
                check(rows.isArray(), "catalog unavailable: " + city.getName());
                List<IConstruction> expected = new ArrayList<>();
                expected.addAll(city.getRuleset().getUnits().values());
                expected.addAll(city.getRuleset().getBuildings().values());
                expected.addAll(PerpetualConstruction.Companion.getPerpetualConstructionsMap().values());
                int index = 0;
                for (IConstruction item : expected) {
                    if (!item.shouldBeDisplayed(city.getCityConstructions(), queue)) { hidden++; continue; }
                    JsonValue row = rows.get(index++);
                    check(row != null && item.getName().equals(row.getString("name")), "native selection/order");
                    entries++;
                    boolean buildable = item.isBuildable(city.getCityConstructions());
                    check(row.getBoolean("buildable") == buildable, "buildability");
                    if (!buildable) blocked++;
                    if (item instanceof INonPerpetualConstruction) {
                        INonPerpetualConstruction finite = (INonPerpetualConstruction) item;
                        int nativeCost = finite.getProductionCost(civ, city);
                        check(nativeCost < 0 ? row.get("cost").isNull() : row.getInt("cost") == nativeCost, "native cost (negative sentinel is null)");
                        int eta = city.getCityConstructions().turnsToConstruction(item.getName(), item instanceof Building || !queue.contains(item.getName()));
                        check(eta >= 0 && eta < Integer.MAX_VALUE ? row.getInt("turns") == eta : row.get("turns").isNull(), "native ETA");
                        Iterator<RejectionReason> reasons = finite.getRejectionReasons(city.getCityConstructions(), queue).iterator();
                        int r = 0;
                        while (reasons.hasNext()) check(reasons.next().getErrorMessage().equals(row.get("rejectionReasons").getString(r++)), "native reason");
                        check(row.get("rejectionReasons").size == r, "extra reasons");
                        String kind = "unit";
                        if (item instanceof Building) {
                            Building b = (Building) item;
                            kind = b.isWonder() ? "wonder" : b.isNationalWonder() ? "nationalWonder" : "building";
                        }
                        check(row.getString("kind").equals(kind), "native classification");
                    } else {
                        projects++;
                        check(row.getString("kind").equals("project") && row.getBoolean("isPerpetual"), "project classification");
                        check(row.get("cost").isNull() && row.get("turns").isNull() && row.get("rejectionReasons").isNull(), "perpetual unsupported metrics");
                    }
                }
                check(rows.size == index, "unexpected catalog item");
                check(queue.equals(city.getCityConstructions().getConstructionQueue()), "queue mutated");
                check(catalog.invoke(null, city).equals(catalog.invoke(null, city)), "unstable repeated read");
            }
        }
        check(cities > 0 && entries > 0 && hidden > 0 && projects > 0, "empty smoke coverage");
        out.println("CATALOG_SMOKE_OK cities=" + cities + " entries=" + entries + " blocked=" + blocked + " projects=" + projects + " hidden=" + hidden);
        System.exit(0);
    }
}
