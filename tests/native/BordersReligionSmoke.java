import com.badlogic.gdx.utils.JsonReader;
import com.badlogic.gdx.utils.JsonValue;
import com.unciv.UncivGame;
import com.unciv.models.metadata.GameSettings;
import com.unciv.models.ruleset.RulesetCache;
import com.unciv.logic.files.UncivFiles;
import com.unciv.logic.GameInfo;
import com.unciv.logic.city.City;
import com.unciv.logic.city.managers.CityReligionManager;
import com.unciv.logic.civilization.Civilization;
import com.unciv.logic.map.tile.Tile;
import java.nio.file.*;
import java.lang.reflect.Method;
import java.util.*;

/** Actual installed official/custom JAR parity; only the private in-memory fixture changes. */
public class BordersReligionSmoke {
    static Method borders, religion;
    static void check(boolean ok,String message) { if(!ok) throw new AssertionError(message); }
    static JsonValue read(Method m,City c) throws Exception {
        JsonValue value=new JsonReader().parse((String)m.invoke(null,c));
        check(value.isObject(),"unavailable "+m.getName()+" "+c.getName()); return value;
    }
    static void identity(JsonValue value,com.unciv.models.Religion r) {
        if(r==null) { check(value.isNull(),"expected no religion"); return; }
        check(value.getString("name").equals(r.getName()),"religion id");
        check(value.getString("displayName").equals(r.getReligionDisplayName()),"display name");
        check(value.getString("iconName").equals(r.getIconName()),"religion icon");
    }
    static Set<String> owned(City c) {
        Set<String> result=new HashSet<>();
        for(Tile t:c.getCiv().getGameInfo().getTileMap().getTileList()) if(t.getOwningCity()==c) result.add(t.getPosition().toString());
        return result;
    }
    public static void main(String[] args) throws Exception {
        var out=new java.io.PrintStream(new java.io.FileOutputStream(java.io.FileDescriptor.out),true);
        UncivGame game=new UncivGame(true);UncivGame.Companion.setCurrent(game);
        game.setSettings(new GameSettings()); RulesetCache.INSTANCE.loadRulesets(true,false);
        byte[] source=Files.readAllBytes(Path.of(args[0]));
        GameInfo gi=UncivFiles.Companion.gameInfoFromString(new String(source,java.nio.charset.StandardCharsets.UTF_8));
        borders=StatDaemon.class.getDeclaredMethod("borderExpansion",City.class);borders.setAccessible(true);
        religion=StatDaemon.class.getDeclaredMethod("religionDetails",City.class);religion.setAccessible(true);
        int cities=0, rows=0, holy=0, noMajority=0;City fixture=null;
        for(Civilization civ:gi.getCivilizations()) {
            if(civ.isBarbarian()||civ.isSpectator()) continue;
            civ.updateStatsForNextTurn();
            for(City c:civ.getCities()) {
                cities++;if(fixture==null)fixture=c;
                var manager=c.getReligion();var before=manager.getPressures();var owned=owned(c);
                int culture=c.getExpansion().getCultureStored();
                JsonValue b=read(borders,c),r=read(religion,c);
                check(b.getInt("storedCulture")==culture,"stored culture");
                check(b.getInt("cultureToNextTile")==c.getExpansion().getCultureToNextTile(),"native threshold");
                float rate=c.getCityStats().getCurrentCityStats().getCulture();
                check(b.getFloat("culturePerTurn")==rate,"native rate");
                boolean available=c.getExpansion().getChoosableTiles().iterator().hasNext();
                check(b.getBoolean("hasChoosableTiles")==available,"choosable");
                if(rate>0 && available)check(b.getInt("turns")==Math.max(1,(int)Math.ceil((c.getExpansion().getCultureToNextTile()-culture)/rate)),"UI exact ETA");
                else check(b.get("turns").isNull(),"stopped ETA");
                Tile tile=c.getExpansion().chooseNewTileToOwn();
                if(tile==null)check(b.get("nextTile").isNull(),"no next tile");
                else check(b.get("nextTile").getInt("x")==tile.getPosition().getX()&&b.get("nextTile").getInt("y")==tile.getPosition().getY(),"native next tile");
                check(r.getBoolean("enabled")==gi.isReligionEnabled(),"enabled");
                identity(r.get("majority"),manager.getMajorityReligion());if(r.get("majority").isNull())noMajority++;
                identity(r.get("holyCityOf"),gi.getReligions().get(manager.getReligionThisIsTheHolyCityOf()));
                check(r.getBoolean("blockedHolyCity")==manager.isBlockedHolyCity(),"blocked holy");
                if(!r.get("holyCityOf").isNull())holy++;
                var followers=manager.getNumberOfFollowers();var incoming=manager.getPressuresFromSurroundingCities();
                check(r.get("religions").size==followers.size(),"follower rows");int prev=Integer.MAX_VALUE;
                for(JsonValue row:r.get("religions")) {
                    rows++;String name=row.getString("name");identity(row,gi.getReligions().get(name));
                    check(row.getInt("followers")==followers.get(name),"followers");
                    check(row.getInt("followers")<=prev,"native descending order");prev=row.getInt("followers");
                    check(row.getInt("pressure")==before.get(name),"accumulated pressure");
                    check(row.getInt("pressurePerTurn")==incoming.get(name),"incoming pressure");
                    check(row.getBoolean("hasPressure")==incoming.containsKey(name),"blank pressure presence");
                }
                check(before.equals(manager.getPressures())&&owned.equals(owned(c))&&culture==c.getExpansion().getCultureStored(),"read mutated city");
                check(borders.invoke(null,c).equals(borders.invoke(null,c)) && religion.invoke(null,c).equals(religion.invoke(null,c)),"unstable projection");
            }
        }
        check(cities>0 && rows>0 && holy>0,"historical fixture coverage");
        // Controlled no-majority: maximum pressure alone must not qualify. No adoption effects.
        List<String> names=new ArrayList<>(gi.getReligions().keySet());Collections.sort(names);check(names.size()>=3,"three religions required");
        City c=fixture;var original=c.getReligion();int population=c.getPopulation().getPopulation();
        c.getPopulation().setPopulation(12);
        CityReligionManager test=new CityReligionManager();c.setReligion(test);test.setTransients(c);
        check(read(religion,c).get("majority").isNull()&&read(religion,c).get("religions").size==0,"no religion");
        test.addPressure(names.get(0),350,false);test.addPressure(names.get(1),300,false);test.addPressure(names.get(2),250,false);test.setTransients(c);
        check(test.getPressures().get(names.get(0))>test.getPressures().get(names.get(1)),"fixture max pressure");
        check(read(religion,c).get("majority").isNull(),"maximum pressure is NOT majority");
        test.addPressure(names.get(0),10000,false);test.setTransients(c);
        check(read(religion,c).get("majority").getString("name").equals(names.get(0)),"real follower majority");
        test.setReligionThisIsTheHolyCityOf(names.get(1));test.setBlockedHolyCity(false);
        check(read(religion,c).get("holyCityOf").getString("name").equals(names.get(1))&&!read(religion,c).getBoolean("blockedHolyCity"),"holy city independent of majority");
        test.setBlockedHolyCity(true);check(read(religion,c).getBoolean("blockedHolyCity"),"former holy city");
        c.setReligion(original);c.getPopulation().setPopulation(population);
        float rate=c.getCityStats().getCurrentCityStats().getCulture();int stored=c.getExpansion().getCultureStored();
        c.getCityStats().getCurrentCityStats().setCulture(0);c.getExpansion().setCultureStored(0);
        check(read(borders,c).get("turns").isNull()&&read(borders,c).getInt("storedCulture")==0,"zero culture != unknown");
        c.getCityStats().getCurrentCityStats().setCulture(2.5f);c.getExpansion().setCultureStored(c.getExpansion().getCultureToNextTile()+1);
        check(read(borders,c).getInt("turns")==1,"ready ETA clamps to one");
        List<Tile> neutral=new ArrayList<>();for(Tile t:gi.getTileMap().getTileList())if(t.getOwningCity()==null){neutral.add(t);t.setOwningCity(c);}
        var exhausted=read(borders,c);check(!exhausted.getBoolean("hasChoosableTiles")&&exhausted.get("turns").isNull()&&exhausted.get("nextTile").isNull(),"exhausted expansion");
        for(Tile t:neutral)t.setOwningCity(null);
        c.getCityStats().getCurrentCityStats().setCulture(rate);c.getExpansion().setCultureStored(stored);
        check(Arrays.equals(source,Files.readAllBytes(Path.of(args[0]))),"input save changed");
        out.println("BORDERS_RELIGION_OK version="+UncivGame.Companion.getVERSION().getText()+" cities="+cities+" rows="+rows+" holy="+holy+" noMajority="+noMajority+" edgeCases=none,pressureNotMajority,holy,formerHoly,zero,ready,exhausted,readStability");
        System.exit(0);
    }
}
