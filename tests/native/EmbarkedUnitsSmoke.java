import com.badlogic.gdx.utils.JsonReader;
import com.badlogic.gdx.utils.JsonValue;
import com.unciv.UncivGame;
import com.unciv.models.metadata.GameSettings;
import com.unciv.models.ruleset.RulesetCache;
import com.unciv.logic.files.UncivFiles;
import com.unciv.logic.GameInfo;
import com.unciv.logic.civilization.Civilization;
import com.unciv.logic.map.mapunit.MapUnit;
import com.unciv.logic.map.tile.Tile;
import java.nio.file.*;
import java.util.*;

/** Read-only archive parity; mutations below affect only private in-memory objects. */
public class EmbarkedUnitsSmoke {
    static void check(boolean ok, String message) { if (!ok) throw new AssertionError(message); }
    static String key(String owner, int x, int y, String name) { return owner+"|"+x+","+y+"|"+name; }
    static Set<String> exported(GameInfo gi) {
        StringBuilder sb = new StringBuilder("{"); StatDaemon.appendEmbarkedUnits(sb, gi); sb.append("}");
        JsonValue data = new JsonReader().parse(sb.toString()).get("__embarkedUnits__");
        Set<String> keys = new HashSet<>();
        for (JsonValue civ : data) for (JsonValue unit : civ)
            keys.add(key(civ.name, unit.getInt("x"), unit.getInt("y"), unit.getString("name")));
        return keys;
    }
    static String key(MapUnit u) { return key(u.getOwner(), (int)u.getTile().getPosition().getX(), (int)u.getTile().getPosition().getY(),u.getName()); }
    public static void main(String[] args) throws Exception {
        java.io.PrintStream out = new java.io.PrintStream(new java.io.FileOutputStream(java.io.FileDescriptor.out),true);
        UncivGame game = new UncivGame(true); UncivGame.Companion.setCurrent(game);
        game.setSettings(new GameSettings()); RulesetCache.INSTANCE.loadRulesets(true,false);
        GameInfo gi = UncivFiles.Companion.gameInfoFromString(Files.readString(Path.of(args[0])));
        Set<String> keys = exported(gi); int barbs=0, normal=0, naval=0, land=0;
        MapUnit barb=null, regular=null; Tile water=null, ground=null;
        for (Tile tile:gi.getTileMap().getTileList()) { if(tile.isWater())water=tile; else ground=tile; }
        for (Civilization civ:gi.getCivilizations()) {
            if(civ.isSpectator())continue;
            Iterator<MapUnit> units=civ.getUnits().getCivUnits().iterator();
            while(units.hasNext()) {
                MapUnit u=units.next();
                check(keys.contains(key(u))==u.isEmbarked(),"native export mismatch "+key(u));
                if(u.isEmbarked()) { if(civ.isBarbarian()){barbs++;barb=u;}else normal++; }
                if(!u.getBaseUnit().isLandUnit()){naval++;check(!keys.contains(key(u)),"naval/air embarked");}
                else if(!u.getTile().isWater()){land++;if(!civ.isBarbarian())regular=u;}
            }
        }
        check(barbs>0 && naval>0 && land>0 && barb!=null && regular!=null,"fixture coverage");
        // Force normal land unit into water, and barbarian onto land, without a move/save.
        regular.setCurrentTile(water); check(regular.isEmbarked() && exported(gi).contains(key(regular)),"normal embark");
        barb.setCurrentTile(ground); check(!barb.isEmbarked() && !exported(gi).contains(key(barb)),"barbarian on land");
        java.lang.reflect.Field waterFlag = regular.getCache().getClass().getDeclaredField("canMoveOnWater");
        waterFlag.setAccessible(true); waterFlag.setBoolean(regular.getCache(),true);
        check(!regular.isEmbarked() && !exported(gi).contains(key(regular)),"water-walking must not embark");
        out.println("EMBARKED_SMOKE_OK barbarians="+barbs+" normal="+normal+" navalOrAir="+naval+" land="+land+" normalWater/land/waterWalker=PASS");
        System.exit(0);
    }
}
