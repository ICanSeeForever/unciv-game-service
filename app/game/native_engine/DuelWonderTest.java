import com.badlogic.gdx.utils.*;
import com.unciv.logic.map.*;
import com.unciv.logic.map.tile.*;
import com.unciv.models.ruleset.*;
import com.unciv.models.ruleset.tile.*;
import com.unciv.logic.map.mapgenerator.NaturalWonderGenerator;
import java.io.*;
import java.util.*;

/** Offline synthetic-map regression tests; never generates or publishes a game. */
public final class DuelWonderTest {
    static Ruleset rules;
    static int checks;
    static void check(boolean value,String label) {
        if(!value) throw new AssertionError(label);
        checks++; System.out.println("PASS "+label);
    }
    static TileMap map(String source) {
        TileMap map=new TileMap();
        for(int x=-7;x<=7;x++) for(int y=-7;y<=7;y++) {
            Tile t=new Tile(); t.setPosition(new HexCoord(x,y)); t.baseTerrain="Plains"; map.getTileList().add(t);
        }
        map.getMapParameters().getMapSize().setHeight(15);
        map.setTransients(rules,false); map.assignContinents(TileMap.AssignContinentsMode.Reassign);
        if(source!=null) {
            Tile center=map.get(0,0);
            NaturalWonderGenerator.Companion.placeNaturalWonder(rules.getTerrains().get(source),center);
        }
        return map;
    }
    static void terrain(TileMap map,int x,int y,String name) {
        map.get(x,y).setBaseTerrain(rules.getTerrains().get(name));
    }
    static JsonValue request(String source,String... candidates) {
        JsonValue req=new JsonValue(JsonValue.ValueType.object);
        JsonValue forbidden=new JsonValue(JsonValue.ValueType.array);
        for(String s:Arrays.asList("Mount Fuji","Mount Kailash","Mount Sinai","Sri Pada","Uluru","El Dorado","Fountain of Youth")) forbidden.addChild(new JsonValue(s));
        req.addChild("forbidden",forbidden);
        JsonValue plans=new JsonValue(JsonValue.ValueType.array); req.addChild("sources",plans);
        if(source!=null) {
            JsonValue plan=new JsonValue(JsonValue.ValueType.object); plans.addChild(plan);
            plan.addChild("source",new JsonValue(source)); plan.addChild("x",new JsonValue(0L)); plan.addChild("y",new JsonValue(0L));
            JsonValue names=new JsonValue(JsonValue.ValueType.array); plan.addChild("candidates",names);
            for(String s:candidates) names.addChild(new JsonValue(s));
        }
        return req;
    }
    static DuelWonder.Result apply(TileMap map,String source,String... names) {
        DuelWonder.Result r=DuelWonder.applyPlan(map,rules,request(source,names));
        System.out.println(r.report.toJson(JsonWriter.OutputType.json)); return r;
    }
    static void hill(TileMap map,int x,int y) {
        map.get(x,y).setTerrainFeatures(java.util.Collections.singletonList("Hill"));
    }
    public static void main(String[] args) throws Exception {
        Json json=new Json(); json.setIgnoreUnknownFields(true);
        rules=new Ruleset();
        String path=args.length==0 ? "/jsons/Civ V - Gods & Kings/Terrains.json" : args[0];
        InputStream input=DuelWonderTest.class.getResourceAsStream(path);
        if(input==null) throw new IllegalStateException("missing builtin terrain resource");
        ArrayList<Terrain> terrains=json.fromJson(ArrayList.class,Terrain.class,input);
        for(Terrain t:terrains) rules.getTerrains().put(t.getName(),t);
        for(Terrain t:terrains) t.setTransients();
        TileResource resource=new TileResource(); resource.setName("Test resource");
        resource.setResourceType(ResourceType.Bonus); rules.getTileResources().put(resource.getName(),resource);

        TileMap m=map("Fountain of Youth");
        DuelWonder.Result r=apply(m,"Fountain of Youth","Old Faithful","Grand Mesa","Cerro de Potosi");
        check(r.map==null && r.report.getBoolean("retryWholeMap"),"exhaustion_returns_no_partial_map");
        check("Fountain of Youth".equals(m.get(0,0).getNaturalWonder()),"input_unchanged_on_failure");

        m=map("Fountain of Youth"); hill(m,1,0);
        r=apply(m,"Fountain of Youth","Old Faithful","Cerro de Potosi");
        check(r.map!=null && "Cerro de Potosi".equals(r.map.get(0,0).getNaturalWonder()),"ordered_candidate_fallback_native");
        check("Fountain of Youth".equals(m.get(0,0).getNaturalWonder()) && "Plains".equals(m.get(0,0).baseTerrain),"input_unchanged_on_success");
        check(!r.report.get("provenance").get(0).getBoolean("occursOnSkipped"),"known_original_retained");

        m=map("Fountain of Youth");
        r=apply(m,"Fountain of Youth","Barringer Crater");
        check(r.map==null && r.report.get("attempts").get(0).getString("reason").startsWith("occursOn:"),"known_original_occursOn_enforced");

        m=map("Mount Sinai");
        r=apply(m,"Mount Sinai","Barringer Crater");
        check(r.map!=null && r.report.get("provenance").get(0).getBoolean("occursOnSkipped"),"Mountain_erasure_skip_recorded");
        check(r.report.get("provenance").get(0).get("lastTerrain").isNull(),"unknown_original_not_guessed");

        m=map("Mount Sinai"); terrain(m,1,0,"Grassland");
        r=apply(m,"Mount Sinai","Barringer Crater");
        check(r.map==null && r.report.get("attempts").get(0).getString("reason").startsWith("fitsTerrainUniques"),"skip_does_not_skip_native_uniques");

        m=map("Mount Sinai"); m.get(0,0).setTileResource(resource);
        r=apply(m,"Mount Sinai","Barringer Crater");
        check(r.map==null,"resource_at_source_rejected");

        m=map("Mount Sinai");
        m.getStartingLocations().add(new TileMap.StartingLocation(new HexCoord(5,0),"Test",TileMap.StartingLocation.Usage.Normal));
        r=apply(m,"Mount Sinai","Barringer Crater");
        check(r.map!=null,"replacement_near_major_start_allowed");

        m=map("Mount Sinai");
        m.getStartingLocations().add(new TileMap.StartingLocation(new HexCoord(1,0),"City State",TileMap.StartingLocation.Usage.Normal));
        r=apply(m,"Mount Sinai","Barringer Crater");
        check(r.map!=null,"replacement_adjacent_city_state_start_allowed");

        m=map("Mount Sinai"); m.get(0,0).setImprovement("Test improvement");
        r=apply(m,"Mount Sinai","Barringer Crater");
        check(r.map==null,"protected_source_improvement");

        m=map("Mount Sinai");
        NaturalWonderGenerator.Companion.placeNaturalWonder(rules.getTerrains().get("Barringer Crater"),m.get(6,0));
        r=apply(m,"Mount Sinai","Barringer Crater");
        check(r.map==null,"duplicate_candidate_rejected");

        m=map("Mount Sinai");
        NaturalWonderGenerator.Companion.placeNaturalWonder(rules.getTerrains().get("Barringer Crater"),m.get(2,0));
        hill(m,0,1);
        r=apply(m,"Mount Sinai","Cerro de Potosi");
        check(r.map!=null,"nearby_distinct_wonders_allowed_without_spacing");

        m=map("Mount Sinai");
        r=apply(m,"Mount Sinai","Great Barrier Reef");
        check(r.map==null && r.report.get("attempts").get(0).getString("reason").startsWith("wonder_group_size"),"single_source_not_enlarged_to_Reef");

        m=map("Sri Pada"); terrain(m,1,0,"Coast"); terrain(m,0,1,"Mountain");
        terrain(m,-1,0,"Lakes"); terrain(m,-2,0,"Lakes");
        m.get(-2,0).setConnectedByRiver(m.get(-3,0),true,true);
        r=apply(m,"Sri Pada","Rock of Gibraltar");
        check(r.map!=null,"Gibraltar_native_placement");
        check("Coast".equals(r.map.get(-2,0).baseTerrain),"Gibraltar_recursive_lakes");
        check(!r.map.get(-2,0).isConnectedByRiver(r.map.get(-3,0)),"Gibraltar_recursive_river_removal");
        check("Lakes".equals(m.get(-2,0).baseTerrain) && m.get(-2,0).isConnectedByRiver(m.get(-3,0)),"Gibraltar_input_shadow_isolated");

        m=map("Sri Pada"); terrain(m,1,0,"Coast"); terrain(m,0,1,"Mountain");
        terrain(m,-1,0,"Lakes"); terrain(m,-2,0,"Lakes");
        m.get(-2,0).setTileResource(resource);
        r=apply(m,"Sri Pada","Rock of Gibraltar");
        check(r.map==null && r.report.get("attempts").get(0).getString("reason").startsWith("protected_tile_changed"),"Gibraltar_recursive_resource_rollback");
        check("Lakes".equals(m.get(-2,0).baseTerrain) && m.get(-2,0).getResource()!=null,"resource_preserved_after_rollback");

        m=map("Mount Sinai");
        r=apply(m,null);
        check(r.map==null && r.report.getString("reason").startsWith("unlisted_forbidden"),"unlisted_forbidden_rejected");
        r=apply(m,"Mount Sinai","Uluru");
        check(r.map==null,"forbidden_candidate_rejected");

        m=map("Mount Sinai"); m.get(0,0).baseTerrain="Desert"; m.get(0,0).setTerrainTransients();
        r=apply(m,"Mount Sinai","Barringer Crater");
        check(r.map==null && r.report.getString("reason").startsWith("unknown_original_not_Mountain"),"skip_only_verifiable_Mountain_erasure");

        m=map("Mount Sinai");
        NaturalWonderGenerator.Companion.placeNaturalWonder(rules.getTerrains().get("Fountain of Youth"),m.get(6,0));
        JsonValue multi=request("Mount Sinai","Barringer Crater");
        JsonValue second=request("Fountain of Youth","Grand Mesa").get("sources").get(0);
        second.get("x").set(new JsonValue(6L)); multi.get("sources").addChild(second);
        r=DuelWonder.applyPlan(m,rules,multi);
        check(r.map==null && r.report.get("attempts").get(0).getBoolean("accepted"),"whole_plan_rollback_after_first_success");
        check("Mount Sinai".equals(m.get(0,0).getNaturalWonder()) && "Fountain of Youth".equals(m.get(6,0).getNaturalWonder()),"whole_plan_input_unchanged");

        m=map("Sri Pada"); terrain(m,1,0,"Coast"); terrain(m,0,1,"Mountain");
        terrain(m,-1,0,"Lakes"); terrain(m,-2,0,"Lakes"); terrain(m,-3,0,"Lakes");
        NaturalWonderGenerator.Companion.placeNaturalWonder(rules.getTerrains().get("Barringer Crater"),m.get(-4,0));
        r=apply(m,"Sri Pada","Rock of Gibraltar");
        check(r.map!=null,"untouched_wonder_not_blanket_revalidated_after_neighbor_conversion");
        check("Barringer Crater".equals(r.map.get(-4,0).getNaturalWonder()),"untouched_wonder_preserved_after_neighbor_conversion");

        m=map(null);
        for(Tile tile:m.getValues()) tile.setBaseTerrain(rules.getTerrains().get("Ocean"));
        NaturalWonderGenerator.Companion.placeNaturalWonder(rules.getTerrains().get("Great Barrier Reef"),m.get(2,1));
        NaturalWonderGenerator.Companion.placeNaturalWonder(rules.getTerrains().get("Great Barrier Reef"),m.get(3,1));
        r=apply(m,null);
        check(r.map!=null,"retained_connected_two_tile_Reef");
        m.get(3,1).setNaturalWonder(null); m.get(3,1).setTerrainTransients();
        r=apply(m,null);
        check(r.map==null && r.report.getString("reason").startsWith("wonder_group_size"),"retained_Reef_group_size_checked");

        m=map(null);
        for(Tile tile:m.getValues()) tile.setBaseTerrain(rules.getTerrains().get("Ocean"));
        NaturalWonderGenerator.Companion.placeNaturalWonder(rules.getTerrains().get("Great Barrier Reef"),m.get(0,0));
        NaturalWonderGenerator.Companion.placeNaturalWonder(rules.getTerrains().get("Great Barrier Reef"),m.get(1,0));
        r=apply(m,null);
        check(r.map!=null,"untouched_Reef_not_blanket_revalidated_for_latitude");

        m=map("Fountain of Youth"); hill(m,1,0);
        r=apply(m,"Fountain of Youth","Cerro de Potosi");
        Set<String> forbidden=new HashSet<>(Arrays.asList("El Dorado","Fountain of Youth",
            "Mount Fuji","Mount Kailash","Mount Sinai","Uluru","Sri Pada"));
        JsonValue finalReport=DuelWonder.validateFinal(m,r.map,r.map,rules,forbidden);
        check(finalReport.getBoolean("success"),"final_validation_preserves_original_known_provenance");
        TileMap changed=r.map.clone(); changed.setTransients(rules,false);
        changed.get(0,0).setNaturalWonder("Barringer Crater"); changed.get(0,0).setTerrainTransients();
        finalReport=DuelWonder.validateFinal(m,changed,changed,rules,forbidden);
        check(!finalReport.getBoolean("success") && finalReport.getString("reason").startsWith("occursOn"),
            "final_validation_does_not_infer_unknown_from_replacement_Mountain");

        m=map(null); terrain(m,0,0,"Grassland"); terrain(m,1,0,"Coast"); terrain(m,0,1,"Mountain");
        NaturalWonderGenerator.Companion.placeNaturalWonder(rules.getTerrains().get("Rock of Gibraltar"),m.get(0,0));
        r=apply(m,null);
        check(r.map!=null && r.report.get("provenance").size==0,
            "untouched_wonder_needs_no_original_provenance");

        m=map("Sri Pada"); terrain(m,1,0,"Coast"); terrain(m,0,1,"Mountain"); terrain(m,-1,0,"Lakes");
        r=apply(m,"Sri Pada","Rock of Gibraltar");
        check(r.map!=null && r.report.get("attempts").get(0).get("neighborChanges").size>0,
            "successful_neighbor_changes_audited");

        // Exact collision safety, distinct from proximity eligibility.
        m=map("Mount Sinai");
        m.getStartingLocations().add(new TileMap.StartingLocation(new HexCoord(0,0),"Rome",TileMap.StartingLocation.Usage.Normal));
        r=apply(m,"Mount Sinai","Barringer Crater");
        check(r.map==null && r.report.get("attempts").get(0).getString("reason").startsWith("protected_tile_changed"),"exact_source_start_collision_rejected");
        check("Mount Sinai".equals(m.get(0,0).getNaturalWonder()),"start_collision_input_unchanged");

        for(String occupant:Arrays.asList("start","unit","city")) {
            m=map("Sri Pada"); terrain(m,1,0,"Coast"); terrain(m,0,1,"Mountain");
            terrain(m,-1,0,"Lakes"); terrain(m,-2,0,"Lakes");
            if(occupant.equals("start"))
                m.getStartingLocations().add(new TileMap.StartingLocation(new HexCoord(-2,0),"City State",TileMap.StartingLocation.Usage.Normal));
            else if(occupant.equals("unit")) {
                com.unciv.logic.map.mapunit.MapUnit unit=new com.unciv.logic.map.mapunit.MapUnit();
                com.unciv.models.ruleset.unit.BaseUnit base=new com.unciv.models.ruleset.unit.BaseUnit();
                com.unciv.models.ruleset.unit.UnitType type=new com.unciv.models.ruleset.unit.UnitType();
                type.setName("Melee"); rules.getUnitTypes().put("Melee",type);
                base.setName("Warrior"); base.setUnitType("Melee"); base.setRuleset(rules);
                rules.getUnits().put("Warrior",base); unit.setName("Warrior"); unit.setBaseUnit(base);
                com.unciv.logic.GameInfo gi=new com.unciv.logic.GameInfo(); gi.setRuleset(rules); gi.setTileMap(m);
                java.lang.reflect.Field globals=com.unciv.logic.GameInfo.class.getDeclaredField("combinedGlobalUniques");
                globals.setAccessible(true); globals.set(gi,new com.unciv.models.ruleset.GlobalUniques());
                com.unciv.logic.civilization.Civilization civ=new com.unciv.logic.civilization.Civilization();
                civ.setGameInfo(gi); civ.setNation(new com.unciv.models.ruleset.nation.Nation()); gi.getCivilizations().add(civ);
                unit.setCiv(civ); unit.setOwner("Rome");
                m.get(-2,0).setMilitaryUnit(unit);
            }
            else {
                com.unciv.logic.city.City city=new com.unciv.logic.city.City();
                com.unciv.logic.GameInfo gi=new com.unciv.logic.GameInfo(); gi.setRuleset(rules); gi.setTileMap(m); m.setGameInfo(gi);
                com.unciv.logic.civilization.Civilization civ=new com.unciv.logic.civilization.Civilization("Rome"); civ.setGameInfo(gi);
                city.setCiv(civ);
                m.get(-2,0).setOwningCity(city);
            }
            r=apply(m,"Sri Pada","Rock of Gibraltar");
            check(r.map==null && r.report.get("attempts").get(0).getString("reason").startsWith("protected_tile_changed"),"recursive_conversion_"+occupant+"_collision_rejected");
            check("Lakes".equals(m.get(-2,0).baseTerrain),"recursive_"+occupant+"_rollback");
        }

        // Unchanged permitted wonders remain valid even next to every class of start.
        for(String allowed:Arrays.asList("Great Barrier Reef","Krakatoa","Cerro de Potosi")) {
            m=map(null);
            if(!allowed.equals("Cerro de Potosi"))
                for(Tile tile:m.getValues()) tile.setBaseTerrain(rules.getTerrains().get("Ocean"));
            NaturalWonderGenerator.Companion.placeNaturalWonder(rules.getTerrains().get(allowed),m.get(0,0));
            if(allowed.equals("Great Barrier Reef"))
                NaturalWonderGenerator.Companion.placeNaturalWonder(rules.getTerrains().get(allowed),m.get(1,0));
            m.getStartingLocations().add(new TileMap.StartingLocation(new HexCoord(2,0),"Rome",TileMap.StartingLocation.Usage.Normal));
            m.getStartingLocations().add(new TileMap.StartingLocation(new HexCoord(-1,0),"City State",TileMap.StartingLocation.Usage.Normal));
            r=apply(m,null);
            check(r.map!=null,"untouched_"+allowed+"_near_starts_allowed");
            finalReport=DuelWonder.validateFinal(m,r.map,r.map,rules,forbidden);
            check(finalReport.getBoolean("success"),"final_untouched_"+allowed+"_near_starts_allowed");
        }

        m=map("Mount Sinai");
        r=apply(m,"Mount Sinai","Barringer Crater");
        changed=r.map.clone(); changed.setTransients(rules,false);
        changed.get(0,0).setTileResource(resource);
        finalReport=DuelWonder.validateFinal(m,r.map,changed,rules,forbidden);
        check(!finalReport.getBoolean("success") && finalReport.getString("reason").startsWith("final_wonder_tile_changed"),
            "final_added_resource_on_replacement_rejected");
        m=map("Cerro de Potosi"); r=apply(m,null);
        changed=r.map.clone(); changed.setTransients(rules,false);
        changed.get(0,0).baseTerrain="Desert"; changed.get(0,0).setTerrainTransients();
        finalReport=DuelWonder.validateFinal(m,r.map,changed,rules,forbidden);
        check(!finalReport.getBoolean("success") && finalReport.getString("reason").startsWith("final_wonder_tile_changed"),
            "final_untouched_wonder_terrain_mutation_rejected");

        System.out.println("DUEL_WONDER_TESTS_OK checks="+checks);
        System.exit(0);
    }
}
