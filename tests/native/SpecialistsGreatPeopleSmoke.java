import com.badlogic.gdx.utils.JsonReader;
import com.badlogic.gdx.utils.JsonValue;
import com.unciv.UncivGame;
import com.unciv.models.metadata.GameSettings;
import com.unciv.models.ruleset.*;
import com.unciv.models.stats.*;
import com.unciv.models.Counter;
import com.unciv.logic.files.UncivFiles;
import com.unciv.logic.GameInfo;
import com.unciv.logic.city.*;
import com.unciv.logic.civilization.Civilization;
import java.nio.file.*;
import java.lang.reflect.Method;
import java.util.*;

/** Real deployed-JAR parity and isolated in-memory pool regression. No save writes. */
public class SpecialistsGreatPeopleSmoke {
    static void check(boolean ok, String message) { if (!ok) throw new AssertionError(message); }
    static Method specialists, people;
    static JsonValue rows(Method method, City c) throws Exception {
        JsonValue rows = new JsonReader().parse((String) method.invoke(null, c));
        check(rows.isArray(), "unavailable " + method.getName() + " " + c.getName()); return rows;
    }
    static JsonValue find(JsonValue rows, String name) {
        for (JsonValue row : rows) if (row.getString("name").equals(name)) return row;
        throw new AssertionError("missing " + name);
    }
    public static void main(String[] args) throws Exception {
        java.io.PrintStream out = new java.io.PrintStream(new java.io.FileOutputStream(java.io.FileDescriptor.out), true);
        UncivGame game = new UncivGame(true); UncivGame.Companion.setCurrent(game);
        game.setSettings(new GameSettings()); RulesetCache.INSTANCE.loadRulesets(true, false);
        GameInfo gi = UncivFiles.Companion.gameInfoFromString(Files.readString(Path.of(args[0])));
        specialists = StatDaemon.class.getDeclaredMethod("specialistDetails", City.class); specialists.setAccessible(true);
        people = StatDaemon.class.getDeclaredMethod("greatPeople", City.class); people.setAccessible(true);
        int cities=0, slots=0, gp=0, modifiers=0; City fixture=null;
        for (Civilization civ : gi.getCivilizations()) {
            if (civ.isBarbarian() || civ.isSpectator()) continue;
            civ.updateStatsForNextTurn();
            for (City c : civ.getCities()) {
                cities++; if (fixture==null) fixture=c;
                Counter<String> before=c.getPopulation().getNewSpecialists().clone();
                for (JsonValue row : rows(specialists,c)) {
                    slots++; String name=row.getString("name");
                    check(row.getInt("assigned")==before.get(name), "assigned");
                    check(row.getInt("slots")==c.getPopulation().getMaxSpecialists().get(name), "slots");
                    Stats stats=c.getCityStats().getStatsOfSpecialist(name);
                    for (Stat stat : Stat.values()) check(row.get("yields").getFloat(stat.name(),0)==stats.get(stat), "yield "+stat);
                    Specialist spec=c.getRuleset().getSpecialists().get(name);
                    for (String unit : spec.getGreatPersonPoints().keySet()) check(row.get("greatPersonPoints").getInt(unit)==spec.getGreatPersonPoints().get(unit),"specialist GPP");
                }
                GreatPersonPointsBreakdown breakdown=new GreatPersonPointsBreakdown(c);
                for (JsonValue row : rows(people,c)) {
                    gp++;String name=row.getString("name");
                    check(row.getInt("rate")==c.getGreatPersonPoints().get(name), "city rate");
                    check(row.getInt("threshold")==civ.getGreatPeople().getPointsRequiredForGreatPerson(name),"threshold");
                    boolean local=false;
                    try { local=(Boolean)civ.getGreatPeople().getClass().getMethod("usesCityPoints",String.class).invoke(civ.getGreatPeople(),name); } catch(NoSuchMethodException official){}
                    Counter<?> pool=local ? (Counter<?>)c.getClass().getMethod("getStoredGreatPersonPoints").invoke(c):civ.getGreatPeople().getGreatPersonPointsCounter();
                    check(row.getString("scope").equals(local?"city":"civilization") && row.getInt("points")==pool.get(name),"pool");
                    int count=0;
                    for(int kind=0;kind<2;kind++) for(GreatPersonPointsBreakdown.Entry entry: kind==0?breakdown.getBasePoints():breakdown.getPercentBonuses()) {
                        if(!entry.getCounter().containsKey(name))continue;
                        JsonValue source=row.get("sources").get(count++);
                        check(source.getString("source").equals(entry.getSource()) && source.getString("kind").equals(kind==0?"base":"percent") && source.getInt("value")==entry.getCounter().get(name),"source");
                        if(kind==1)modifiers++;
                    }
                    check(count==row.get("sources").size,"extra sources");
                }
                check(before.equals(c.getPopulation().getNewSpecialists()), "allocations mutated");
                check(people.invoke(null,c).equals(people.invoke(null,c)),"unstable read");
            }
        }
        check(cities>0 && slots>0 && gp>0,"fixture empty");
        // Force distinct city vs empire counters in memory, including a no-income stored GP.
        String unit="Great Scientist";
        fixture.getCiv().getGreatPeople().getGreatPersonPointsCounter().put(unit,71);
        boolean custom=false;
        try {
            gi.getGameParameters().getClass().getMethod("setGreatPersonPointsInCities",boolean.class).invoke(gi.getGameParameters(),true);
            @SuppressWarnings("unchecked") Counter<String> pool=(Counter<String>)fixture.getClass().getMethod("getStoredGreatPersonPoints").invoke(fixture);
            pool.put(unit,37); custom=true;
            JsonValue row=find(rows(people,fixture),unit);
            check(row.getString("scope").equals("city") && row.getInt("points")==37,"custom city progress");
            // Native CivWideGreatPersonPoints exception (test object only).
            fixture.getCiv().getEquivalentUnit(unit).getUniques().add("Great Person points for this unit accumulate empire-wide");
            fixture.getCiv().getEquivalentUnit(unit).getRulesetUniqueMap().addUnique(new com.unciv.models.ruleset.unique.Unique("Great Person points for this unit accumulate empire-wide",null,null));
            row=find(rows(people,fixture),unit);
            check(row.getString("scope").equals("civilization") && row.getInt("points")==71,"custom empire-wide exception");
            gi.getGameParameters().getClass().getMethod("setGreatPersonPointsInCities",boolean.class).invoke(gi.getGameParameters(),false);
        } catch(NoSuchMethodException official) {}
        JsonValue row=find(rows(people,fixture),unit);
        check(row.getString("scope").equals("civilization") && row.getInt("points")==71,"classic empire progress");
        out.println("GP_SMOKE_OK cities="+cities+" specialists="+slots+" gp="+gp+" modifiers="+modifiers+" customCityAndException="+custom);
        System.exit(0);
    }
}
