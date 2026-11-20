"""Centralized Cypher for identity-safe graph operations.

Person writes and relationship endpoints use ``person_id`` exclusively.
Name-based queries in this module are search operations used by
``PersonResolver`` or display/context reads; they never create or merge a
Person node.
"""


# ---------------------------------------------------------------------------
# Person identity and migration
# ---------------------------------------------------------------------------

FIND_PERSONS_MISSING_ID = """
MATCH (p:Person)
WHERE p.person_id IS NULL
RETURN elementId(p) AS element_id
"""

ASSIGN_PERSON_ID = """
MATCH (p:Person)
WHERE elementId(p) = $element_id AND p.person_id IS NULL
SET p.person_id = $person_id
RETURN p.person_id AS person_id
"""

NORMALIZE_PERSON_DEFAULTS = """
MATCH (p:Person)
FOREACH (_ IN CASE WHEN p.sex IS NULL THEN [1] ELSE [] END |
    SET p.sex = 'unknown')
FOREACH (_ IN CASE WHEN p.placeholder IS NULL THEN [1] ELSE [] END |
    SET p.placeholder = false)
FOREACH (_ IN CASE
    WHEN p.name_lower IS NULL AND p.name IS NOT NULL THEN [1] ELSE [] END |
    SET p.name_lower = toLower(p.name))
RETURN count(p) AS person_count
"""

CREATE_PERSON_ID_CONSTRAINT = """
CREATE CONSTRAINT person_person_id_unique IF NOT EXISTS
FOR (p:Person) REQUIRE p.person_id IS UNIQUE
"""

CREATE_CHARACTER = """
CREATE (p:Person {person_id: $person_id})
SET
    p.name         = $name,
    p.name_lower   = CASE WHEN $name IS NULL THEN null ELSE toLower($name) END,
    p.sex          = $sex,
    p.placeholder  = $is_placeholder,
    p.birth_order  = $birth_order,
    p.sibling_position = $sibling_position,
    p.sex_position = $sex_position,
    p.exists_from  = $exists_from,
    p.exists_until = $exists_until
RETURN p
"""

GET_PERSON_BY_ID = """
MATCH (p:Person {person_id: $person_id})
OPTIONAL MATCH (parent:Person)-[:FAMILY {relation: 'parent_of'}]->(p)
OPTIONAL MATCH (spouse:Person)-[:FAMILY {relation: 'spouse_of'}]-(p)
OPTIONAL MATCH (sibling:Person)-[:FAMILY {relation: 'sibling_of'}]-(p)
OPTIONAL MATCH (p)-[:FAMILY {relation: 'parent_of'}]->(child:Person)
OPTIONAL MATCH (p)-[:HAS_ATTRIBUTE]->(attribute:Attribute)
OPTIONAL MATCH (p)-[:SIBLING_ORDER {relation: 'older_than'}]->(younger:Person)
OPTIONAL MATCH (older:Person)-[:SIBLING_ORDER {relation: 'older_than'}]->(p)
RETURN p,
       collect(DISTINCT parent.person_id) AS parent_ids,
       collect(DISTINCT spouse.person_id) AS spouse_ids,
       collect(DISTINCT sibling.person_id) AS sibling_ids,
       collect(DISTINCT child.person_id) AS child_ids,
       collect(DISTINCT younger.person_id) AS younger_sibling_ids,
       collect(DISTINCT older.person_id) AS older_sibling_ids,
       collect(DISTINCT {key: attribute.key, value: attribute.value}) AS attributes
"""

FIND_PERSON_CANDIDATES_BY_NAME = """
MATCH (p:Person)
WHERE p.name_lower = toLower($name)
   OR any(alias IN coalesce(p.aliases, []) WHERE toLower(alias) = toLower($name))
OPTIONAL MATCH (parent:Person)-[:FAMILY {relation: 'parent_of'}]->(p)
OPTIONAL MATCH (spouse:Person)-[:FAMILY {relation: 'spouse_of'}]-(p)
OPTIONAL MATCH (sibling:Person)-[:FAMILY {relation: 'sibling_of'}]-(p)
OPTIONAL MATCH (p)-[:FAMILY {relation: 'parent_of'}]->(child:Person)
OPTIONAL MATCH (p)-[:HAS_ATTRIBUTE]->(attribute:Attribute)
OPTIONAL MATCH (p)-[:SIBLING_ORDER {relation: 'older_than'}]->(younger:Person)
OPTIONAL MATCH (older:Person)-[:SIBLING_ORDER {relation: 'older_than'}]->(p)
RETURN p,
       collect(DISTINCT parent.person_id) AS parent_ids,
       collect(DISTINCT spouse.person_id) AS spouse_ids,
       collect(DISTINCT sibling.person_id) AS sibling_ids,
       collect(DISTINCT child.person_id) AS child_ids,
       collect(DISTINCT younger.person_id) AS younger_sibling_ids,
       collect(DISTINCT older.person_id) AS older_sibling_ids,
       collect(DISTINCT {key: attribute.key, value: attribute.value}) AS attributes
ORDER BY p.person_id
"""

FIND_UNNAMED_PERSON_CANDIDATES = """
MATCH (p:Person)
WHERE (coalesce(p.placeholder, false) = true OR p.name IS NULL)
OPTIONAL MATCH (parent:Person)-[:FAMILY {relation: 'parent_of'}]->(p)
OPTIONAL MATCH (spouse:Person)-[:FAMILY {relation: 'spouse_of'}]-(p)
OPTIONAL MATCH (sibling:Person)-[:FAMILY {relation: 'sibling_of'}]-(p)
OPTIONAL MATCH (p)-[:FAMILY {relation: 'parent_of'}]->(child:Person)
OPTIONAL MATCH (p)-[:SIBLING_ORDER {relation: 'older_than'}]->(younger:Person)
OPTIONAL MATCH (older:Person)-[:SIBLING_ORDER {relation: 'older_than'}]->(p)
WITH p,
     collect(DISTINCT parent.person_id) AS candidate_parent_ids,
     collect(DISTINCT spouse.person_id) AS candidate_spouse_ids,
     collect(DISTINCT sibling.person_id) AS candidate_sibling_ids,
     collect(DISTINCT child.person_id) AS candidate_child_ids,
     collect(DISTINCT younger.person_id) AS candidate_younger_sibling_ids,
     collect(DISTINCT older.person_id) AS candidate_older_sibling_ids
WHERE (size($parent_ids) + size($spouse_ids) + size($sibling_ids) +
       size($child_ids) + size($younger_sibling_ids) +
       size($older_sibling_ids)) > 0
  AND all(parent_id IN $parent_ids WHERE parent_id IN candidate_parent_ids)
  AND all(spouse_id IN $spouse_ids WHERE spouse_id IN candidate_spouse_ids)
  AND all(sibling_id IN $sibling_ids WHERE sibling_id IN candidate_sibling_ids)
  AND all(child_id IN $child_ids WHERE child_id IN candidate_child_ids)
  AND all(person_id IN $younger_sibling_ids
          WHERE person_id IN candidate_younger_sibling_ids)
  AND all(person_id IN $older_sibling_ids
          WHERE person_id IN candidate_older_sibling_ids)
  AND ($sex = 'unknown' OR coalesce(p.sex, 'unknown') IN ['unknown', $sex])
  AND ($birth_order IS NULL OR p.birth_order IS NULL OR p.birth_order = $birth_order)
  AND ($sibling_position IS NULL OR p.sibling_position IS NULL OR p.sibling_position = $sibling_position)
  AND ($sex_position IS NULL OR p.sex_position IS NULL OR p.sex_position = $sex_position)
RETURN p, candidate_parent_ids AS parent_ids,
       candidate_spouse_ids AS spouse_ids,
       candidate_sibling_ids AS sibling_ids,
       candidate_child_ids AS child_ids,
       candidate_younger_sibling_ids AS younger_sibling_ids,
       candidate_older_sibling_ids AS older_sibling_ids
ORDER BY p.person_id
"""

FIND_CHILD_CANDIDATES = """
MATCH (p:Person)
OPTIONAL MATCH (parent:Person)-[:FAMILY {relation: 'parent_of'}]->(p)
WITH p, collect(DISTINCT parent.person_id) AS candidate_parent_ids
WHERE size($parent_ids) > 0
  AND all(parent_id IN $parent_ids WHERE parent_id IN candidate_parent_ids)
RETURN p, candidate_parent_ids AS parent_ids
ORDER BY p.person_id
"""

FIND_CHILD_CANDIDATES_FOR_ANY_PARENT = """
MATCH (parent:Person)-[:FAMILY {relation: 'parent_of'}]->(p:Person)
WHERE parent.person_id IN $parent_ids
WITH p, collect(DISTINCT parent.person_id) AS matched_parent_ids
OPTIONAL MATCH (all_parent:Person)-[:FAMILY {relation: 'parent_of'}]->(p)
RETURN p, collect(DISTINCT all_parent.person_id) AS parent_ids,
       matched_parent_ids
ORDER BY p.person_id
"""

RENAME_PERSON = """
MATCH (p:Person {person_id: $person_id})
WITH p, p.name AS old_name
SET p.aliases = CASE
        WHEN old_name IS NULL OR toLower(old_name) = toLower($name)
          OR any(alias IN coalesce(p.aliases, []) WHERE toLower(alias) = toLower(old_name))
        THEN coalesce(p.aliases, [])
        ELSE coalesce(p.aliases, []) + old_name
    END,
    p.name = $name,
    p.name_lower = toLower($name),
    p.placeholder = false
RETURN p
"""

UPDATE_PERSON_CLUES = """
MATCH (p:Person {person_id: $person_id})
WITH p,
     coalesce(p.sex, 'unknown') AS old_sex,
     p.birth_order AS old_birth_order,
     p.sibling_position AS old_sibling_position,
     p.sex_position AS old_sex_position
WITH p, old_sex, old_birth_order, old_sibling_position, old_sex_position,
     (old_sex <> 'unknown' AND $sex <> 'unknown' AND old_sex <> $sex) AS sex_conflict,
     (old_birth_order IS NOT NULL AND $birth_order IS NOT NULL
      AND old_birth_order <> $birth_order) AS birth_order_conflict,
     (old_sibling_position IS NOT NULL AND $sibling_position IS NOT NULL
      AND old_sibling_position <> $sibling_position) AS sibling_position_conflict,
     (old_sex_position IS NOT NULL AND $sex_position IS NOT NULL
      AND old_sex_position <> $sex_position) AS sex_position_conflict
FOREACH (_ IN CASE WHEN old_sex = 'unknown' AND $sex <> 'unknown' THEN [1] ELSE [] END |
    SET p.sex = $sex)
FOREACH (_ IN CASE WHEN old_birth_order IS NULL AND $birth_order IS NOT NULL THEN [1] ELSE [] END |
    SET p.birth_order = $birth_order)
FOREACH (_ IN CASE WHEN old_sibling_position IS NULL AND $sibling_position IS NOT NULL THEN [1] ELSE [] END |
    SET p.sibling_position = $sibling_position)
FOREACH (_ IN CASE WHEN old_sex_position IS NULL AND $sex_position IS NOT NULL THEN [1] ELSE [] END |
    SET p.sex_position = $sex_position)
RETURN p, sex_conflict, birth_order_conflict,
       sibling_position_conflict, sex_position_conflict
"""

ADD_PERSON_ALIAS = """
MATCH (p:Person {person_id: $person_id})
SET p.aliases = CASE
    WHEN p.name IS NOT NULL AND toLower(p.name) = toLower($alias) THEN coalesce(p.aliases, [])
    WHEN any(value IN coalesce(p.aliases, []) WHERE toLower(value) = toLower($alias)) THEN coalesce(p.aliases, [])
    ELSE coalesce(p.aliases, []) + $alias
END
RETURN p
"""

ASSIGN_PERSON_NAME_AND_CLUES = """
MATCH (p:Person {person_id: $person_id})
WITH p,
     coalesce(p.sex, 'unknown') AS old_sex,
     p.birth_order AS old_birth_order,
     p.sibling_position AS old_sibling_position,
     p.sex_position AS old_sex_position
WHERE (old_sex = 'unknown' OR $sex = 'unknown' OR old_sex = $sex)
  AND (old_birth_order IS NULL OR $birth_order IS NULL OR old_birth_order = $birth_order)
  AND (old_sibling_position IS NULL OR $sibling_position IS NULL
       OR old_sibling_position = $sibling_position)
  AND (old_sex_position IS NULL OR $sex_position IS NULL
       OR old_sex_position = $sex_position)
WITH p, p.name AS old_name
SET p.aliases = CASE
        WHEN old_name IS NULL OR toLower(old_name) = toLower($name)
          OR any(alias IN coalesce(p.aliases, [])
                 WHERE toLower(alias) = toLower(old_name))
        THEN coalesce(p.aliases, [])
        ELSE coalesce(p.aliases, []) + old_name
    END,
    p.name = $name,
    p.name_lower = toLower($name),
    p.placeholder = false,
    p.sex = CASE WHEN coalesce(p.sex, 'unknown') = 'unknown' AND $sex <> 'unknown'
                 THEN $sex ELSE coalesce(p.sex, 'unknown') END,
    p.birth_order = coalesce(p.birth_order, $birth_order),
    p.sibling_position = coalesce(p.sibling_position, $sibling_position),
    p.sex_position = coalesce(p.sex_position, $sex_position)
RETURN p
"""

RECONCILE_CHILD_GROUP = """
MATCH (parent:Person)
WHERE parent.person_id IN $parent_ids
WITH collect(parent) AS parents
WHERE size(parents) = size($parent_ids)
OPTIONAL MATCH (existing:Person)
WHERE existing.person_id IN [row IN $updates | row.person_id]
WITH parents, collect(existing) AS existing_people
WHERE size(existing_people) = size($updates)
  AND all(row IN $updates WHERE any(p IN existing_people WHERE
      p.person_id = row.person_id
      AND (coalesce(p.sex, 'unknown') = 'unknown' OR row.sex = 'unknown'
           OR p.sex = row.sex)
      AND (p.birth_order IS NULL OR row.birth_order IS NULL
           OR p.birth_order = row.birth_order)
      AND (p.sibling_position IS NULL OR row.sibling_position IS NULL
           OR p.sibling_position = row.sibling_position)
      AND (p.sex_position IS NULL OR row.sex_position IS NULL
           OR p.sex_position = row.sex_position)))
FOREACH (row IN $updates |
    FOREACH (p IN [candidate IN existing_people
                   WHERE candidate.person_id = row.person_id] |
        SET p.sex = CASE
                WHEN coalesce(p.sex, 'unknown') = 'unknown' AND row.sex <> 'unknown'
                THEN row.sex ELSE coalesce(p.sex, 'unknown') END,
            p.birth_order = coalesce(p.birth_order, row.birth_order),
            p.sibling_position = coalesce(p.sibling_position, row.sibling_position),
            p.sex_position = coalesce(p.sex_position, row.sex_position)
        FOREACH (parent IN parents |
            MERGE (parent)-[edge:FAMILY {relation: 'parent_of'}]->(p)
            ON CREATE SET edge.valid_from = $valid_from,
                          edge.valid_until = null)))
FOREACH (row IN $creations |
    CREATE (child:Person {
        person_id: row.person_id,
        name: null,
        name_lower: null,
        sex: row.sex,
        placeholder: true,
        birth_order: row.birth_order,
        sibling_position: row.sibling_position,
        sex_position: row.sex_position,
        exists_from: $valid_from,
        exists_until: null
    })
    FOREACH (parent IN parents |
        CREATE (parent)-[:FAMILY {
            relation: 'parent_of', valid_from: $valid_from, valid_until: null
        }]->(child)))
RETURN size($updates) AS updated, size($creations) AS created
"""

GET_CONSOLIDATION_SNAPSHOT = """
MATCH (keep:Person {person_id: $keep_id})
MATCH (duplicate:Person {person_id: $duplicate_id})
OPTIONAL MATCH (keep)-[:HAS_ATTRIBUTE]->(ka:Attribute)
OPTIONAL MATCH (duplicate)-[:HAS_ATTRIBUTE]->(da:Attribute)
RETURN keep, duplicate,
       collect(DISTINCT {key: ka.key, value: ka.value}) AS keep_attributes,
       collect(DISTINCT {key: da.key, value: da.value}) AS duplicate_attributes,
       (EXISTS { MATCH (keep)-[:SIBLING_ORDER*1..]->(duplicate) }
        OR EXISTS { MATCH (duplicate)-[:SIBLING_ORDER*1..]->(keep) }) AS order_conflict
"""

GET_CONSOLIDATION_RELATIONSHIPS = """
MATCH (p:Person)-[r:FAMILY|SOCIAL|SIBLING_ORDER]-(other)
WHERE p.person_id IN [$keep_id, $duplicate_id]
RETURN DISTINCT p.person_id AS owner_id,
       type(r) AS relationship_type,
       r.relation AS relation,
       properties(r) AS properties,
       startNode(r).person_id AS source_person_id,
       endNode(r).person_id AS target_person_id,
       CASE WHEN other:Concept THEN other.name_lower ELSE null END AS concept_key
"""

CONSOLIDATE_PERSONS = """
MATCH (keep:Person {person_id: $keep_id})
MATCH (duplicate:Person {person_id: $duplicate_id})
CALL (keep, duplicate) {
    MATCH (duplicate)-[original:FAMILY]->(target:Person)
    WHERE target <> keep
    OPTIONAL MATCH (keep)-[existing:FAMILY {relation: original.relation}]-(target)
    WITH keep, original, target, head(collect(existing)) AS existing
    FOREACH (_ IN CASE
        WHEN original.relation IN ['spouse_of', 'sibling_of']
             AND existing IS NOT NULL THEN [] ELSE [1] END |
        MERGE (keep)-[moved:FAMILY {relation: original.relation}]->(target)
        ON CREATE SET moved = properties(original))
    DELETE original
    RETURN count(*) AS outgoing_family_count
}
CALL (keep, duplicate) {
    MATCH (source:Person)-[original:FAMILY]->(duplicate)
    WHERE source <> keep
    OPTIONAL MATCH (source)-[existing:FAMILY {relation: original.relation}]-(keep)
    WITH keep, source, original, head(collect(existing)) AS existing
    FOREACH (_ IN CASE
        WHEN original.relation IN ['spouse_of', 'sibling_of']
             AND existing IS NOT NULL THEN [] ELSE [1] END |
        MERGE (source)-[moved:FAMILY {relation: original.relation}]->(keep)
        ON CREATE SET moved = properties(original))
    DELETE original
    RETURN count(*) AS incoming_family_count
}
CALL (keep, duplicate) {
    MATCH (duplicate)-[original:SOCIAL]->(target)
    WHERE target <> keep
    MERGE (keep)-[moved:SOCIAL {relation: original.relation}]->(target)
    ON CREATE SET moved = properties(original)
    DELETE original
    RETURN count(*) AS outgoing_social_count
}
CALL (keep, duplicate) {
    MATCH (source:Person)-[original:SOCIAL]->(duplicate)
    WHERE source <> keep
    MERGE (source)-[moved:SOCIAL {relation: original.relation}]->(keep)
    ON CREATE SET moved = properties(original)
    DELETE original
    RETURN count(*) AS incoming_social_count
}
CALL (keep, duplicate) {
    MATCH (duplicate)-[original:SIBLING_ORDER]->(younger:Person)
    WHERE younger <> keep
    MERGE (keep)-[moved:SIBLING_ORDER {relation: 'older_than'}]->(younger)
    ON CREATE SET moved = properties(original)
    DELETE original
    RETURN count(*) AS outgoing_order_count
}
CALL (keep, duplicate) {
    MATCH (older:Person)-[original:SIBLING_ORDER]->(duplicate)
    WHERE older <> keep
    MERGE (older)-[moved:SIBLING_ORDER {relation: 'older_than'}]->(keep)
    ON CREATE SET moved = properties(original)
    DELETE original
    RETURN count(*) AS incoming_order_count
}
CALL (keep, duplicate) {
    MATCH (duplicate)-[original:HAS_ATTRIBUTE]->(attribute:Attribute)
    OPTIONAL MATCH (keep)-[existing:HAS_ATTRIBUTE {key: original.key}]->(:Attribute)
    WITH keep, original, attribute, head(collect(existing)) AS existing
    FOREACH (_ IN CASE WHEN existing IS NULL THEN [1] ELSE [] END |
        MERGE (keep)-[moved:HAS_ATTRIBUTE {key: original.key}]->(attribute))
    DELETE original
    RETURN count(*) AS attribute_count
}
WITH keep, duplicate,
     [value IN coalesce(keep.aliases, []) + coalesce(duplicate.aliases, []) +
        CASE WHEN duplicate.name IS NULL THEN [] ELSE [duplicate.name] END
      WHERE coalesce(keep.name, duplicate.name) IS NULL
         OR toLower(value) <> toLower(coalesce(keep.name, duplicate.name))]
     AS all_aliases
SET keep.aliases = reduce(unique = [], value IN all_aliases |
        CASE WHEN any(existing IN unique WHERE toLower(existing) = toLower(value))
             THEN unique ELSE unique + value END),
    keep.name = coalesce(keep.name, duplicate.name),
    keep.name_lower = coalesce(keep.name_lower, duplicate.name_lower),
    keep.sex = CASE WHEN coalesce(keep.sex, 'unknown') = 'unknown'
                    THEN coalesce(duplicate.sex, 'unknown') ELSE keep.sex END,
    keep.birth_order = coalesce(keep.birth_order, duplicate.birth_order),
    keep.sibling_position = coalesce(keep.sibling_position, duplicate.sibling_position),
    keep.sex_position = coalesce(keep.sex_position, duplicate.sex_position),
    keep.exists_from = CASE
        WHEN keep.exists_from IS NULL THEN duplicate.exists_from
        WHEN duplicate.exists_from IS NULL THEN keep.exists_from
        ELSE CASE WHEN keep.exists_from <= duplicate.exists_from
                  THEN keep.exists_from ELSE duplicate.exists_from END END,
    keep.exists_until = CASE
        WHEN keep.exists_until IS NULL OR duplicate.exists_until IS NULL THEN null
        ELSE CASE WHEN keep.exists_until >= duplicate.exists_until
                  THEN keep.exists_until ELSE duplicate.exists_until END END,
    keep.placeholder = coalesce(keep.name, duplicate.name) IS NULL,
    keep.merged_person_ids = reduce(
        unique = coalesce(keep.merged_person_ids, []),
        value IN coalesce(duplicate.merged_person_ids, []) + [duplicate.person_id] |
        CASE WHEN value IN unique THEN unique ELSE unique + value END)
DETACH DELETE duplicate
RETURN keep.person_id AS person_id
"""

SET_ATTRIBUTE = """
MATCH (p:Person {person_id: $person_id})
MERGE (p)-[r:HAS_ATTRIBUTE {key: $key}]->(a:Attribute {key: $key})
ON CREATE SET
    a.value       = $value,
    a.valid_from  = $valid_from,
    a.valid_until = $valid_until
ON MATCH SET
    a.value       = $value,
    a.valid_from  = $valid_from,
    a.valid_until = $valid_until
RETURN a
"""


# ---------------------------------------------------------------------------
# Family relationships (canonical direction, ID endpoints)
# ---------------------------------------------------------------------------

CREATE_FAMILY_EDGE = """
MATCH (a:Person {person_id: $source_id})
MATCH (b:Person {person_id: $target_id})
MERGE (a)-[r:FAMILY {relation: $relation}]->(b)
ON CREATE SET
    r.valid_from  = $valid_from,
    r.valid_until = $valid_until
RETURN type(r) AS rel_type, r.relation AS relation
"""

CREATE_SYMMETRIC_FAMILY_EDGE = """
MATCH (a:Person {person_id: $source_id})
MATCH (b:Person {person_id: $target_id})
OPTIONAL MATCH (a)-[existing:FAMILY {relation: $relation}]-(b)
WITH a, b, collect(existing) AS existing_relationships
FOREACH (_ IN CASE WHEN size(existing_relationships) = 0 THEN [1] ELSE [] END |
    CREATE (a)-[:FAMILY {
        relation: $relation,
        valid_from: $valid_from,
        valid_until: $valid_until
    }]->(b))
RETURN size(existing_relationships) > 0 AS reused_existing,
       size(existing_relationships) AS existing_count
"""

CREATE_SIBLING_ORDER = """
MATCH (older:Person {person_id: $older_id})
MATCH (younger:Person {person_id: $younger_id})
MATCH (sibling_source:Person {person_id: $sibling_source_id})
MATCH (sibling_target:Person {person_id: $sibling_target_id})
WHERE older <> younger
  AND NOT EXISTS {
      MATCH path = (younger)-[:SIBLING_ORDER*1..]->(older)
      WHERE all(edge IN relationships(path) WHERE edge.relation = 'older_than')
  }
OPTIONAL MATCH (sibling_source)-[existing:FAMILY {relation: 'sibling_of'}]-(sibling_target)
WITH older, younger, sibling_source, sibling_target, collect(existing) AS existing_edges
FOREACH (_ IN CASE WHEN size(existing_edges) = 0 THEN [1] ELSE [] END |
    CREATE (sibling_source)-[:FAMILY {
        relation: 'sibling_of', valid_from: $valid_from, valid_until: null
    }]->(sibling_target))
MERGE (older)-[r:SIBLING_ORDER {relation: 'older_than'}]->(younger)
ON CREATE SET r.valid_from = $valid_from,
              r.valid_until = null
RETURN type(r) AS rel_type
"""


# ---------------------------------------------------------------------------
# Social relationships
# ---------------------------------------------------------------------------

CREATE_SOCIAL_EDGE = """
MATCH (a:Person {person_id: $source_id})
MERGE (b:Concept {name_lower: toLower($target)})
ON CREATE SET b.name = $target
MERGE (a)-[r:SOCIAL {relation: $relation}]->(b)
ON CREATE SET
    r.valid_from  = $valid_from,
    r.valid_until = $valid_until
RETURN type(r) AS rel_type
"""

CREATE_SOCIAL_EDGE_TO_PERSON = """
MATCH (a:Person {person_id: $source_id})
MATCH (b:Person {person_id: $target_id})
MERGE (a)-[r:SOCIAL {relation: $relation}]->(b)
ON CREATE SET
    r.valid_from  = $valid_from,
    r.valid_until = $valid_until
RETURN type(r) AS rel_type
"""


# ---------------------------------------------------------------------------
# Temporal subgraph retrieval (display names are intentional output)
# ---------------------------------------------------------------------------

FIND_SUBGRAPH_AT_TIME = """
MATCH (p:Person)
WHERE coalesce(p.placeholder, false) = false
  AND (p.exists_from IS NULL OR p.exists_from <= $event_order)
  AND (p.exists_until IS NULL OR p.exists_until >= $event_order)

OPTIONAL MATCH (p)-[ro:FAMILY]->(o:Person)
WHERE coalesce(o.placeholder, false) = false
  AND (ro.valid_from IS NULL OR ro.valid_from <= $event_order)
  AND (ro.valid_until IS NULL OR ro.valid_until >= $event_order)
  AND (o.exists_from IS NULL OR o.exists_from <= $event_order)
  AND (o.exists_until IS NULL OR o.exists_until >= $event_order)

OPTIONAL MATCH (p)<-[ri:FAMILY]-(i:Person)
WHERE coalesce(i.placeholder, false) = false
  AND (ri.valid_from IS NULL OR ri.valid_from <= $event_order)
  AND (ri.valid_until IS NULL OR ri.valid_until >= $event_order)
  AND (i.exists_from IS NULL OR i.exists_from <= $event_order)
  AND (i.exists_until IS NULL OR i.exists_until >= $event_order)

OPTIONAL MATCH (p)-[rc:FAMILY {relation: 'parent_of'}]->(pc:Person)
WHERE (coalesce(pc.placeholder, false) = true OR pc.name IS NULL)
  AND (rc.valid_from IS NULL OR rc.valid_from <= $event_order)
  AND (pc.exists_from IS NULL OR pc.exists_from <= $event_order)
  AND (pc.exists_until IS NULL OR pc.exists_until >= $event_order)

OPTIONAL MATCH (p)-[:HAS_ATTRIBUTE]->(a:Attribute)
WHERE (a.valid_from IS NULL OR a.valid_from <= $event_order)
  AND (a.valid_until IS NULL OR a.valid_until >= $event_order)

RETURN p,
       collect(DISTINCT {relation: ro.relation, target: o.name}) AS out_relations,
       collect(DISTINCT {relation: ri.relation, source: i.name}) AS in_relations,
       count(DISTINCT pc) AS unnamed_children,
       collect(DISTINCT {key: a.key, value: a.value}) AS attributes
"""

FIND_CHARACTER_SUBGRAPH_AT_TIME = """
MATCH (center:Person {person_id: $person_id})
WHERE (center.exists_from IS NULL OR center.exists_from <= $event_order)
  AND (center.exists_until IS NULL OR center.exists_until >= $event_order)
OPTIONAL MATCH (center)-[r:FAMILY|SOCIAL]-(connected)
WHERE (r.valid_from IS NULL OR r.valid_from <= $event_order)
  AND (r.valid_until IS NULL OR r.valid_until >= $event_order)
  AND (connected.exists_from IS NULL OR connected.exists_from <= $event_order)
  AND (connected.exists_until IS NULL OR connected.exists_until >= $event_order)
RETURN center, r, connected
"""


# ---------------------------------------------------------------------------
# Inferred family relations
# ---------------------------------------------------------------------------

FIND_GRANDPARENT = """
MATCH (gp:Person)-[:FAMILY {relation: 'parent_of'}]->()
      -[:FAMILY {relation: 'parent_of'}]->(gc:Person)
WHERE (gp.exists_from IS NULL OR gp.exists_from <= $event_order)
  AND (gc.exists_from IS NULL OR gc.exists_from <= $event_order)
RETURN gp.name AS grandparent, gc.name AS grandchild
"""

FIND_UNCLE_AUNT = """
MATCH (ua:Person)-[:FAMILY {relation: 'sibling_of'}]-(parent:Person)
      -[:FAMILY {relation: 'parent_of'}]->(niece:Person)
WHERE ua <> niece
  AND (ua.exists_from IS NULL OR ua.exists_from <= $event_order)
  AND (niece.exists_from IS NULL OR niece.exists_from <= $event_order)
RETURN ua.name AS uncle_aunt, niece.name AS niece_nephew
"""

FIND_COUSIN = """
MATCH (c1:Person)<-[:FAMILY {relation: 'parent_of'}]-(p1:Person)
      -[:FAMILY {relation: 'sibling_of'}]-(p2:Person)
      -[:FAMILY {relation: 'parent_of'}]->(c2:Person)
WHERE c1 <> c2
  AND (c1.exists_from IS NULL OR c1.exists_from <= $event_order)
  AND (c2.exists_from IS NULL OR c2.exists_from <= $event_order)
RETURN DISTINCT c1.name AS cousin1, c2.name AS cousin2
"""


# ---------------------------------------------------------------------------
# Timeline events
# ---------------------------------------------------------------------------

CREATE_TIMELINE_EVENT = """
MERGE (e:TimelineEvent {event_order: $order})
ON CREATE SET
    e.description       = $description,
    e.trigger_utterance = $trigger_utterance
RETURN e
"""

GET_ALL_TIMELINE_EVENTS = """
MATCH (e:TimelineEvent)
RETURN e
ORDER BY e.event_order ASC
"""


# ---------------------------------------------------------------------------
# Visualization and context
# ---------------------------------------------------------------------------

GET_GRAPH_DATA = """
MATCH (p:Person)
OPTIONAL MATCH (p)-[r:FAMILY|SOCIAL]->(target)
RETURN p, collect(DISTINCT {
    relation: r.relation,
    target_person_id: CASE WHEN target:Person THEN target.person_id ELSE null END,
    rel_type: type(r)
}) AS edges
"""

GET_ALL_CONTEXT = """
MATCH (p:Person)
WHERE coalesce(p.placeholder, false) = false AND p.name IS NOT NULL
OPTIONAL MATCH (p)-[r:FAMILY]->(other:Person)
WHERE coalesce(other.placeholder, false) = false
OPTIONAL MATCH (p)-[:HAS_ATTRIBUTE]->(a:Attribute)
RETURN p.person_id AS person_id,
       p.name AS name,
       collect(DISTINCT {relation: r.relation, target: other.name}) AS relations,
       collect(DISTINCT {key: a.key, value: a.value}) AS attributes
"""

GET_IDENTITY_CONTEXT = """
MATCH (p:Person)
OPTIONAL MATCH (parent:Person)-[:FAMILY {relation: 'parent_of'}]->(p)
OPTIONAL MATCH (spouse:Person)-[:FAMILY {relation: 'spouse_of'}]-(p)
OPTIONAL MATCH (sibling:Person)-[:FAMILY {relation: 'sibling_of'}]-(p)
OPTIONAL MATCH (p)-[:HAS_ATTRIBUTE]->(attribute:Attribute)
OPTIONAL MATCH (p)-[:SIBLING_ORDER {relation: 'older_than'}]->(younger:Person)
OPTIONAL MATCH (older:Person)-[:SIBLING_ORDER {relation: 'older_than'}]->(p)
RETURN p,
       collect(DISTINCT {person_id: parent.person_id, name: parent.name}) AS parents,
       collect(DISTINCT {person_id: spouse.person_id, name: spouse.name}) AS spouses,
       collect(DISTINCT {person_id: sibling.person_id, name: sibling.name}) AS siblings,
       collect(DISTINCT {person_id: younger.person_id, name: younger.name}) AS younger_siblings,
       collect(DISTINCT {person_id: older.person_id, name: older.name}) AS older_siblings,
       collect(DISTINCT {key: attribute.key, value: attribute.value}) AS attributes
ORDER BY p.person_id
"""

CHECK_PERSON_EXISTS = """
MATCH (p:Person {person_id: $person_id})
RETURN count(p) > 0 AS exists
"""

COUNT_PLACEHOLDER_CHILDREN = """
MATCH (parent:Person {person_id: $parent_id})
      -[:FAMILY {relation: 'parent_of'}]->(child:Person)
WHERE coalesce(child.placeholder, false) = true OR child.name IS NULL
RETURN count(child) AS placeholder_count
"""
