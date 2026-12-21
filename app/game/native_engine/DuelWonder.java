import com.badlogic.gdx.utils.JsonValue;
import com.unciv.logic.map.TileMap;
import com.unciv.logic.map.tile.Tile;
import com.unciv.logic.map.tile.RoadStatus;
import com.unciv.logic.map.mapgenerator.NaturalWonderGenerator;
import com.unciv.models.ruleset.Ruleset;
import com.unciv.models.ruleset.tile.Terrain;
import com.unciv.models.ruleset.tile.TerrainType;
import com.unciv.models.ruleset.unique.GameContext;
import com.unciv.models.ruleset.unique.Unique;
import com.unciv.models.ruleset.unique.UniqueType;
import java.util.*;
import java.util.concurrent.ConcurrentHashMap;

/** Transactional, unpublished-map wonder replacement. Python owns policy and permutation. */
public final class DuelWonder {
    private DuelWonder() {}
    public static final class Result {
        public final TileMap map;
        public final JsonValue report;
        private Result(TileMap map, JsonValue report) { this.map = map; this.report = report; }
    }
    private static final class Rejected extends RuntimeException {
        Rejected(String reason) { super(reason); }
    }
    private static final class Origin {
        final String source, lastTerrain, reason;
        final boolean skip;
        Origin(String source, String lastTerrain, boolean skip, String reason) {
            this.source=source; this.lastTerrain=lastTerrain; this.skip=skip; this.reason=reason;
        }
        JsonValue json(String key) {
            JsonValue v=obj(); put(v,"position",key); put(v,"source",source);
            v.addChild("lastTerrain",lastTerrain==null ? new JsonValue(JsonValue.ValueType.nullValue) : new JsonValue(lastTerrain));
            put(v,"occursOnSkipped",skip); put(v,"reason",reason); return v;
        }
    }

    /** Caller must supply the complete effective forbidden set and staged map with saved starts. */
    public static Result applyPlan(TileMap original, Ruleset ruleset, JsonValue request) {
        JsonValue report=obj(), attempts=arr(), provenance=arr();
        report.addChild("attempts",attempts); report.addChild("provenance",provenance);
        try {
            require(request!=null && request.isObject(),"request_not_object");
            Set<String> forbidden=strings(request.get("forbidden"),"forbidden");
            JsonValue sources=request.get("sources");
            require(sources!=null && sources.isArray(),"sources_not_array");
            TileMap current=shadow(original,ruleset);
            Map<String,List<String>> initial=groups(current,ruleset);
            Map<String,Origin> origins=new LinkedHashMap<>();
            Set<String> footprintKeys=new HashSet<>();
            Map<String,JsonValue> plans=new LinkedHashMap<>();
            Set<String> pending=new LinkedHashSet<>();
            for(JsonValue source:sources) {
                String name=source.getString("source");
                int x=coordinate(source,"x"), y=coordinate(source,"y");
                Tile anchor=current.getOrNull(x,y);
                require(anchor!=null && name.equals(anchor.getNaturalWonder()),"source_anchor_mismatch:"+name);
                require(forbidden.contains(name),"source_not_forbidden:"+name);
                require(!plans.containsKey(name),"duplicate_source:"+name);
                strings(source.get("candidates"),"candidates");
                plans.put(name,source); pending.add(name);
            }
            for(Map.Entry<String,List<String>> group:initial.entrySet()) {
                String name=group.getKey();
                require(!forbidden.contains(name)||plans.containsKey(name),"unlisted_forbidden:"+name);
                footprintKeys.addAll(group.getValue());
                // Untouched allowed wonders are not new placements. Do not infer
                // erased provenance or reapply generator eligibility to them.
                if(!plans.containsKey(name)) continue;
                Terrain wonder=terrain(ruleset,name);
                for(String key:group.getValue()) {
                    Origin origin=origin(wonder,at(current,key));
                    origins.put(key,origin); provenance.addChild(origin.json(key));
                }
            }
            // Global checks are structural: duplicates/groups/footprints, not eligibility.
            validate(current,ruleset,origins,footprintKeys,pending,Collections.emptySet());
            Map<String,String> protectedState=protectedState(original);
            for(Map.Entry<String,JsonValue> plan:plans.entrySet()) {
                String source=plan.getKey();
                List<String> footprint=initial.get(source);
                boolean accepted=false;
                for(JsonValue candidateValue:plan.getValue().get("candidates")) {
                    String candidateName=candidateValue.asString();
                    JsonValue attempt=obj(); put(attempt,"source",source); put(attempt,"candidate",candidateName);
                    attempts.addChild(attempt);
                    try {
                        require(!forbidden.contains(candidateName),"candidate_forbidden");
                        Terrain candidate=terrain(ruleset,candidateName);
                        require(!groups(current,ruleset).containsKey(candidateName),"duplicate_wonder_type");
                        TileMap candidateMap=shadow(current,ruleset);
                        validateGroupSize(candidate,footprint.size());
                        for(String key:footprint) {
                            Tile tile=at(candidateMap,key);
                            require(source.equals(tile.getNaturalWonder()),"source_changed");
                            require(!protectedTile(tile),"source_protected");
                            require(tile.getResource()==null,"resource_at_wonder:"+key);
                            tile.setNaturalWonder(null);
                            tile.setTerrainTransients();
                        }
                        // Check every footprint cell on the same PRE-placement shadow.
                        for(String key:footprint) eligible(candidate,at(candidateMap,key),origins.get(key));
                        Map<String,String> beforeWonders=new HashMap<>();
                        for(Tile tile:current.getValues())
                            if(tile.getNaturalWonder()!=null && !footprint.contains(key(tile)))
                                beforeWonders.put(key(tile),state(tile));
                        for(String key:footprint)
                            NaturalWonderGenerator.Companion.placeNaturalWonder(candidate,at(candidateMap,key));
                        // Reclone: discard lazy coast/river caches populated by predicates before conversion.
                        candidateMap=shadow(candidateMap,ruleset);
                        for(Map.Entry<String,String> p:protectedState.entrySet())
                            require(p.getValue().equals(state(at(candidateMap,p.getKey()))),"protected_tile_changed:"+p.getKey());
                        for(Map.Entry<String,String> w:beforeWonders.entrySet())
                            require(w.getValue().equals(state(at(candidateMap,w.getKey()))),"other_wonder_changed:"+w.getKey());
                        Set<String> nextPending=new LinkedHashSet<>(pending); nextPending.remove(source);
                        validate(candidateMap,ruleset,origins,footprintKeys,nextPending,Collections.emptySet());
                        JsonValue neighborChanges=arr();
                        for(Tile before:current.getValues()) {
                            String position=key(before);
                            if(footprint.contains(position)) continue;
                            String oldState=state(before),newState=state(at(candidateMap,position));
                            if(!oldState.equals(newState)) {
                                JsonValue change=obj(); put(change,"position",position);
                                put(change,"before",oldState); put(change,"after",newState);
                                neighborChanges.addChild(change);
                            }
                        }
                        attempt.addChild("neighborChanges",neighborChanges);
                        current=candidateMap; pending=nextPending; accepted=true;
                        put(attempt,"accepted",true); put(attempt,"reason","native_valid");
                        break;
                    } catch(Rejected e) {
                        put(attempt,"accepted",false); put(attempt,"reason",e.getMessage());
                    }
                }
                require(accepted,"candidates_exhausted:"+source);
            }
            validate(current,ruleset,origins,footprintKeys,Collections.emptySet(),forbidden);
            put(report,"success",true); put(report,"retryWholeMap",false);
            put(report,"reason","native_final_validation_passed");
            put(report,"sourceCount",plans.size());
            return new Result(current,report);
        } catch(Rejected e) {
            put(report,"success",false); put(report,"retryWholeMap",true); put(report,"reason",e.getMessage());
            return new Result(null,report);
        } catch(Exception e) {
            // Programming/engine incompatibilities are fatal, not unlucky map seeds.
            put(report,"success",false); put(report,"retryWholeMap",false);
            put(report,"reason","native_error:"+e.getClass().getSimpleName()+":"+String.valueOf(e.getMessage()));
            return new Result(null,report);
        }
    }

    /** Revalidate after startup/load using ORIGINAL checkpoint provenance, not edited names. */
    public static JsonValue validateFinal(TileMap original, TileMap expected,
                                         TileMap finalized, Ruleset ruleset,
                                         Set<String> forbidden) {
        JsonValue report=obj();
        List<TileMap.StartingLocation> savedStarts=new ArrayList<>(finalized.getStartingLocations());
        try {
            TileMap finalMap=finalized;
            finalMap.getStartingLocations().clear();
            finalMap.getStartingLocations().addAll(original.getStartingLocations());
            finalMap.setStartingLocationsTransients();
            Map<String,Origin> origins=new LinkedHashMap<>();
            Set<String> footprintKeys=new HashSet<>();
            for(Map.Entry<String,List<String>> group:groups(original,ruleset).entrySet())
                for(String key:group.getValue()) {
                    footprintKeys.add(key);
                    if(!group.getKey().equals(at(expected,key).getNaturalWonder()))
                        origins.put(key,origin(terrain(ruleset,group.getKey()),at(original,key)));
                }
            Map<String,List<String>> expectedGroups=groups(expected,ruleset);
            Map<String,List<String>> actualGroups=groups(finalMap,ruleset);
            require(expectedGroups.keySet().equals(actualGroups.keySet()),"final_wonder_names_changed");
            for(String name:expectedGroups.keySet()) {
                require(new HashSet<>(expectedGroups.get(name)).equals(new HashSet<>(actualGroups.get(name))),
                        "final_wonder_footprint_changed:"+name);
                // Startup/load must not alter validated wonder terrain/resources.
                // This is identity preservation, not re-placement of allowed wonders.
                for(String key:expectedGroups.get(name))
                    require(state(at(expected,key)).equals(state(at(finalMap,key))),
                            "final_wonder_tile_changed:"+key);
            }
            validate(finalMap,ruleset,origins,footprintKeys,Collections.emptySet(),forbidden);
            put(report,"success",true); put(report,"retryWholeMap",false);
            put(report,"reason","post_initialization_native_validation_passed");
        } catch(Rejected e) {
            put(report,"success",false); put(report,"retryWholeMap",true); put(report,"reason",e.getMessage());
        } catch(Exception e) {
            put(report,"success",false); put(report,"retryWholeMap",false);
            put(report,"reason","native_error:"+e.getClass().getSimpleName()+":"+String.valueOf(e.getMessage()));
        }
        finalized.getStartingLocations().clear();
        finalized.getStartingLocations().addAll(savedStarts);
        finalized.setStartingLocationsTransients();
        return report;
    }

    private static int coordinate(JsonValue value,String field) {
        JsonValue n=value.get(field);
        require(n!=null && n.isNumber() && n.asDouble()==n.asInt(),"invalid_coordinate:"+field);
        return n.asInt();
    }
    private static Origin origin(Terrain source,Tile tile) {
        // A singleton source occursOn proves the original center regardless of
        // neighbor conversion; Mountain is unknown only for multiple options.
        if(source.getOccursOn().size()==1)
            return new Origin(source.getName(),source.getOccursOn().get(0),false,"source_singleton_occursOn");
        if("Mountain".equals(source.getTurnsInto()) && "Mountain".equals(tile.baseTerrain))
            return new Origin(source.getName(),null,true,"source_turnsInto_Mountain_erased_original");
        // No destructive turnsInto: native clears all features except occursOn, preserving lastTerrain.
        // We deliberately do not guess multi-option provenance from a post-placement tile.
        throw new Rejected("unknown_original_not_Mountain:"+source.getName()+":"+key(tile));
    }
    private static void eligible(Terrain wonder,Tile tile,Origin origin) {
        require(origin!=null,"missing_original_provenance:"+key(tile));
        // Eligibility is terrain-only. Collision safety is checked transactionally
        // against the pre-placement protected cells, including exact start tiles.
        require(origin.skip || wonder.getOccursOn().contains(origin.lastTerrain),"occursOn:"+key(tile));
        require(NaturalWonderGenerator.Companion.fitsTerrainUniques(wonder,tile),"fitsTerrainUniques:"+key(tile));
    }
    private static void validate(TileMap map,Ruleset ruleset,Map<String,Origin> origins,
                                 Set<String> footprintKeys,Set<String> pending,Set<String> forbidden) {
        Map<String,List<String>> groups=groups(map,ruleset);
        Set<String> occupied=new HashSet<>();
        for(Map.Entry<String,List<String>> g:groups.entrySet()) {
            require(!forbidden.contains(g.getKey()),"forbidden_remaining:"+g.getKey());
            Terrain wonder=terrain(ruleset,g.getKey());
            for(String key:g.getValue()) {
                occupied.add(key);
                if(origins.containsKey(key) && !pending.contains(g.getKey()))
                    eligible(wonder,at(map,key),origins.get(key));
            }
        }
        require(occupied.equals(footprintKeys),"wonder_footprint_changed");
    }
    private static Map<String,List<String>> groups(TileMap map,Ruleset ruleset) {
        Map<String,List<String>> result=new LinkedHashMap<>();
        for(Tile tile:map.getValues()) if(tile.getNaturalWonder()!=null)
            result.computeIfAbsent(tile.getNaturalWonder(),k->new ArrayList<>()).add(key(tile));
        for(Map.Entry<String,List<String>> entry:result.entrySet()) {
            validateGroupSize(terrain(ruleset,entry.getKey()),entry.getValue().size());
            Set<String> remaining=new HashSet<>(entry.getValue());
            ArrayDeque<String> queue=new ArrayDeque<>(); queue.add(entry.getValue().get(0));
            remaining.remove(queue.peek());
            while(!queue.isEmpty())
                for(Iterator<Tile> it=at(map,queue.remove()).getNeighbors().iterator();it.hasNext();) {
                    String next=key(it.next());
                    if(remaining.remove(next)) queue.add(next);
                }
            require(remaining.isEmpty(),"duplicate_disconnected_wonder:"+entry.getKey());
        }
        return result;
    }
    private static void validateGroupSize(Terrain wonder,int count) {
        int min=1,max=1;
        Iterator<Unique> matches=wonder.getMatchingUniques(UniqueType.NaturalWonderGroups,new GameContext()).iterator();
        if(matches.hasNext()) {
            Unique group=matches.next();
            min=Integer.parseInt(group.getParams().get(0)); max=Integer.parseInt(group.getParams().get(1));
        }
        require(min>0 && max>=min && count>=min && count<=max,"wonder_group_size:"+wonder.getName());
    }
    private static TileMap shadow(TileMap original,Ruleset ruleset) {
        TileMap copy=original.clone();
        copy.setTileUniqueMapCache(new ConcurrentHashMap<>(original.getTileUniqueMapCache()));
        copy.setTransients(ruleset,false);
        copy.setStartingLocationsTransients();
        // Keep generation continent IDs for mountain wonders (Reassign would erase them).
        copy.assignContinents(TileMap.AssignContinentsMode.Ensure);
        return copy;
    }
    private static Map<String,String> protectedState(TileMap map) {
        Set<String> starts=new HashSet<>();
        for(TileMap.StartingLocation start:map.getStartingLocations())
            starts.add(start.getPosition().getX()+","+start.getPosition().getY());
        Map<String,String> out=new HashMap<>();
        for(Tile tile:map.getValues())
            if(protectedTile(tile)||tile.getResource()!=null||starts.contains(key(tile))) out.put(key(tile),state(tile));
        return out;
    }
    private static boolean protectedTile(Tile tile) {
        return tile.isCityCenter() || tile.getOwningCity()!=null ||
            tile.getMilitaryUnit()!=null || tile.getCivilianUnit()!=null || !tile.getAirUnits().isEmpty() ||
            tile.getImprovement()!=null || tile.hasImprovementInProgress() || tile.getRoadStatus()!=RoadStatus.None;
    }
    /** Includes river edges stored on the other endpoint, not only this tile's three flags. */
    private static String state(Tile tile) {
        List<String> rivers=new ArrayList<>();
        for(Iterator<Tile> it=tile.getNeighbors().iterator();it.hasNext();) {
            Tile n=it.next(); rivers.add(key(n)+":"+tile.isConnectedByRiver(n));
        }
        Collections.sort(rivers);
        return tile.baseTerrain+"|"+tile.getTerrainFeatures()+"|"+tile.getNaturalWonder()+"|"+
            tile.getResource()+"|"+tile.getResourceAmount()+"|"+tile.getImprovement()+"|"+
            tile.getImprovementIsPillaged()+"|"+tile.getImprovementInProgress()+"|"+tile.getTurnsToImprovement()+"|"+
            tile.getRoadStatus()+"|"+tile.getRoadIsPillaged()+"|"+tile.getHasBottomRiver()+"|"+
            tile.getHasBottomLeftRiver()+"|"+tile.getHasBottomRightRiver()+"|"+rivers;
    }
    private static Terrain terrain(Ruleset ruleset,String name) {
        Terrain t=ruleset.getTerrains().get(name);
        require(t!=null && t.getType()==TerrainType.NaturalWonder,"unknown_wonder:"+name); return t;
    }
    private static String key(Tile tile) { return tile.getPosition().getX()+","+tile.getPosition().getY(); }
    private static Tile at(TileMap map,String key) {
        String[] parts=key.split(","); return map.get(Integer.parseInt(parts[0]),Integer.parseInt(parts[1]));
    }
    private static Set<String> strings(JsonValue array,String label) {
        require(array!=null && array.isArray(),label+"_not_array");
        Set<String> result=new LinkedHashSet<>();
        for(JsonValue v:array) {
            require(v.isString()&&!v.asString().isEmpty(),label+"_invalid_string");
            require(result.add(v.asString()),label+"_duplicate");
        }
        return result;
    }
    private static void require(boolean test,String reason) { if(!test) throw new Rejected(reason); }
    private static JsonValue obj() { return new JsonValue(JsonValue.ValueType.object); }
    private static JsonValue arr() { return new JsonValue(JsonValue.ValueType.array); }
    private static void put(JsonValue o,String key,String value) { o.addChild(key,new JsonValue(value)); }
    private static void put(JsonValue o,String key,boolean value) { o.addChild(key,new JsonValue(value)); }
    private static void put(JsonValue o,String key,int value) { o.addChild(key,new JsonValue((long)value)); }
}
