import com.badlogic.gdx.utils.Json;
import com.badlogic.gdx.utils.JsonReader;
import com.badlogic.gdx.utils.JsonValue;
import com.badlogic.gdx.utils.JsonWriter;
import com.unciv.UncivGame;
import com.unciv.json.UncivJsonKt;
import com.unciv.logic.map.TileMap;
import com.unciv.logic.files.UncivFiles;
import com.unciv.models.metadata.GameParameters;
import com.unciv.models.metadata.GameSettings;
import com.unciv.models.ruleset.Ruleset;
import com.unciv.models.ruleset.RulesetCache;
import com.unciv.models.ruleset.tile.Terrain;
import com.unciv.models.ruleset.tile.TerrainType;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;

/** CLI adapter only: native eligibility and mutation live in DuelWonder. No networking. */
public final class DuelPolicyBridge {
    private static Json json() {
        Json j=UncivJsonKt.json(); j.setOutputType(JsonWriter.OutputType.json); return j;
    }
    private static JsonValue read(String path) throws Exception {
        return new JsonReader().parse(new String(Files.readAllBytes(Paths.get(path)),StandardCharsets.UTF_8));
    }
    private static void write(Path path,JsonValue value) throws Exception {
        Files.write(path,value.toJson(JsonWriter.OutputType.json).getBytes(StandardCharsets.UTF_8));
    }
    private static JsonValue object() { return new JsonValue(JsonValue.ValueType.object); }
    private static JsonValue array() { return new JsonValue(JsonValue.ValueType.array); }
    private static void text(JsonValue obj,String key,String value) { obj.addChild(key,new JsonValue(value)); }
    private static JsonValue copy(JsonValue value) {
        return new JsonReader().parse(value.toJson(JsonWriter.OutputType.json));
    }
    private static JsonValue event(String kind,String ru,String en) {
        JsonValue e=object(); text(e,"event",kind); text(e,"ru",ru); text(e,"en",en); return e;
    }
    private static String key(JsonValue tile) {
        JsonValue p=tile.get("position"); return p==null?"0,0":p.getInt("x",0)+","+p.getInt("y",0);
    }
    private static Map<String,JsonValue> tiles(JsonValue map) {
        Map<String,JsonValue> out=new TreeMap<>();
        for(JsonValue t:map.get("tileList")) out.put(key(t),t);
        return out;
    }
    private static void location(JsonValue e,JsonValue plan) {
        e.addChild("x",new JsonValue(plan.getInt("x")));
        e.addChild("y",new JsonValue(plan.getInt("y")));
        e.addChild("order",new JsonValue(plan.getInt("order",-1)));
    }
    private static JsonValue audit(JsonValue report,JsonValue request,JsonValue before,JsonValue after) {
        JsonValue events=array();
        Map<String,JsonValue> plans=new HashMap<>();
        for(JsonValue p:request.get("sources")) plans.put(p.getString("source"),p);
        JsonValue provenance=report.get("provenance");
        if(provenance!=null) for(JsonValue p:provenance) {
            if(p.getBoolean("occursOnSkipped",false)) {
                JsonValue e=event("terrain_check_skipped","Исходный terrain стёрт превращением в Mountain; пропущен только occursOn",
                    "Original terrain erased by Mountain conversion; only occursOn skipped");
                e.addChild("provenance",copy(p)); events.addChild(e);
            }
        }
        JsonValue attempts=report.get("attempts");
        if(attempts!=null) for(JsonValue a:attempts) {
            boolean accepted=a.getBoolean("accepted",false);
            String reason=a.getString("reason","");
            JsonValue e=event(accepted?"replacement_success":
                reason.startsWith("duplicate")?"duplicate_rejected":"placement_rejected",
                accepted?"Замена прошла native-проверки":"Кандидат отклонён native-проверкой",
                accepted?"Replacement passed native checks":"Candidate rejected by native validation");
            text(e,"source",a.getString("source","")); text(e,"target",a.getString("candidate",""));
            text(e,"reason",reason);
            JsonValue plan=plans.get(a.getString("source","")); if(plan!=null) location(e,plan);
            // Retain detailed native evidence, including rollback/changes when provided.
            e.addChild("native",copy(a)); events.addChild(e);
        }
        if(after!=null) {
            Map<String,JsonValue> oldTiles=tiles(before),newTiles=tiles(after);
            for(Map.Entry<String,JsonValue> entry:newTiles.entrySet()) {
                JsonValue old=oldTiles.get(entry.getKey()),now=entry.getValue();
                if(old==null) continue;
                JsonValue fields=array();
                Set<String> names=new TreeSet<>();
                for(JsonValue v:old) names.add(v.name);
                for(JsonValue v:now) names.add(v.name);
                for(String name:names) {
                    JsonValue ov=old.get(name),nv=now.get(name);
                    String os=ov==null?"null":ov.toJson(JsonWriter.OutputType.json);
                    String ns=nv==null?"null":nv.toJson(JsonWriter.OutputType.json);
                    if(!os.equals(ns)) fields.addChild(new JsonValue(name));
                }
                if(fields.size>0) {
                    JsonValue e=event("tile_changed","Изменение тайла после native-размещения",
                        "Tile changed by native placement");
                    text(e,"coordinates",entry.getKey()); e.addChild("fields",fields);
                    e.addChild("before",copy(old)); e.addChild("after",copy(now)); events.addChild(e);
                }
            }
        }
        boolean ok=report.getBoolean("success",false);
        JsonValue last=event(ok?"final_validation":"replacement_exhausted",
            ok?"Финальные проверки размещения и повторов пройдены":"Карта отклонена; требуется новая генерация",
            ok?"Final placement and duplicate checks passed":"Map rejected; whole generation retry required");
        text(last,"reason",report.getString("reason","")); events.addChild(last);
        return events;
    }
    public static void main(String[] args) {
        try {
            boolean inspect=args.length==3 && args[0].equals("inspect");
            boolean apply=args.length==4 && args[0].equals("apply");
            boolean verify=args.length==5 && args[0].equals("verify");
            if(!inspect&&!apply&&!verify) throw new IllegalArgumentException("inspect STAGED OUTPUT | apply STAGED PLAN OUTPUT | verify ORIGINAL REPLACED FINAL OUTPUT");
            UncivGame game=new UncivGame(true);
            UncivGame.Companion.setCurrent(game); game.setSettings(new GameSettings());
            RulesetCache.INSTANCE.loadRulesets(true,false);
            JsonValue root=read(args[1]);
            if(!root.has("_duelStaging")) throw new IllegalArgumentException("Only a DuelStaging checkpoint may be edited");
            GameParameters gp=json().fromJson(GameParameters.class,root.get("gameParameters").toJson(JsonWriter.OutputType.json));
            Ruleset rules=RulesetCache.INSTANCE.getComplexRuleset(gp);
            Path out=Paths.get(args[args.length-1]); Files.createDirectories(out);
            if(verify) {
                JsonValue expectedRoot=read(args[2]),finalRoot=read(args[3]);
                TileMap original=json().fromJson(TileMap.class,root.get("tileMap").toJson(JsonWriter.OutputType.json));
                TileMap expected=json().fromJson(TileMap.class,expectedRoot.get("tileMap").toJson(JsonWriter.OutputType.json));
                TileMap finalized=UncivFiles.Companion.gameInfoFromString(finalRoot.toJson(JsonWriter.OutputType.json)).getTileMap();
                for(TileMap m:Arrays.asList(original,expected)) {
                    m.setTransients(rules,false); m.setStartingLocationsTransients();
                    m.assignContinents(TileMap.AssignContinentsMode.Ensure);
                }
                Set<String> forbidden=new HashSet<>(Arrays.asList("El Dorado","Fountain of Youth",
                    "Mount Fuji","Mount Kailash","Mount Sinai","Uluru","Sri Pada"));
                JsonValue nativeReport=DuelWonder.validateFinal(original,expected,finalized,rules,forbidden);
                JsonValue report=object();
                boolean ok=nativeReport.getBoolean("success",false);
                text(report,"status",ok?"ok":nativeReport.getBoolean("retryWholeMap",false)?"retry":"fatal");
                JsonValue events=array();
                JsonValue e=event(ok?"final_native_validation":"final_native_rejected",
                    ok?"Финальный сейв прошёл native-проверки размещения":"Финальный сейв отклонён native-проверкой",
                    ok?"Final save passed native placement validation":"Final save rejected by native validation");
                text(e,"reason",nativeReport.getString("reason","")); events.addChild(e);
                report.addChild("audit",events); report.addChild("native",nativeReport);
                write(out.resolve("validation.json"),report);
            } else if(inspect) {
                JsonValue records=array();
                List<String> names=new ArrayList<>(rules.getTerrains().keySet()); Collections.sort(names);
                for(String name:names) {
                    Terrain t=rules.getTerrains().get(name);
                    if(t.getType()!=TerrainType.NaturalWonder) continue;
                    JsonValue r=object(); text(r,"name",name); text(r,"type","NaturalWonder");
                    r.addChild("weight",new JsonValue(t.getWeight()));
                    JsonValue occurs=array();
                    for(String value:t.getOccursOn()) occurs.addChild(new JsonValue(value));
                    r.addChild("occursOn",occurs);
                    text(r,"turnsInto",t.getTurnsInto());
                    JsonValue uniques=array();
                    for(String value:t.getUniques()) uniques.addChild(new JsonValue(value));
                    r.addChild("uniques",uniques);
                    r.addChild("ownFaith",new JsonValue(t.getFaith()));
                    records.addChild(r);
                }
                write(out.resolve("wonders.json"),records);
            } else {
                JsonValue request=read(args[2]);
                JsonValue before=copy(root.get("tileMap"));
                TileMap map=json().fromJson(TileMap.class,before.toJson(JsonWriter.OutputType.json));
                map.setTransients(rules,false); map.setStartingLocationsTransients();
                map.assignContinents(TileMap.AssignContinentsMode.Ensure);
                DuelWonder.Result result=DuelWonder.applyPlan(map,rules,request);
                JsonValue report=object();
                boolean ok=result.report.getBoolean("success",false);
                text(report,"status",ok?"ok":result.report.getBoolean("retryWholeMap",false)?"retry":"fatal");
                JsonValue after=result.map==null?null:new JsonReader().parse(json().toJson(result.map));
                report.addChild("audit",audit(result.report,request,before,after));
                report.addChild("native",copy(result.report));
                if(ok) {
                    root.remove("tileMap"); root.addChild("tileMap",after);
                    write(out.resolve("replaced.json"),root);
                }
                write(out.resolve("result.json"),report);
            }
            System.exit(0);
        } catch(Throwable t) { t.printStackTrace(System.err); System.exit(1); }
    }
}
