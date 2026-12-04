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
FOREACH (_ IN CASE WHEN p.story_id IS NULL THEN [1] ELSE [] END |
    SET p.story_id = 'default')
FOREACH (_ IN CASE
    WHEN p.name_lower IS NULL AND p.name IS NOT NULL THEN [1] ELSE [] END |
    SET p.name_lower = toLower(p.name))
RETURN count(p) AS person_count
"""

CREATE_PERSON_ID_CONSTRAINT = """
CREATE CONSTRAINT person_person_id_unique IF NOT EXISTS
FOR (p:Person) REQUIRE p.person_id IS UNIQUE
"""

CREATE_ATTRIBUTE_FACT_ID_CONSTRAINT = """
CREATE CONSTRAINT attribute_version_fact_id_unique IF NOT EXISTS
FOR (version:AttributeVersion) REQUIRE version.fact_id IS UNIQUE
"""

CREATE_ATTRIBUTE_LOOKUP_INDEX = """
CREATE INDEX attribute_version_person_key IF NOT EXISTS
FOR (version:AttributeVersion) ON (version.person_id, version.key_normalized)
"""

CREATE_RELATIONSHIP_ID_CONSTRAINT = """
CREATE CONSTRAINT relationship_version_id_unique IF NOT EXISTS
FOR (version:RelationshipVersion) REQUIRE version.relationship_id IS UNIQUE
"""

CREATE_RELATIONSHIP_LOOKUP_INDEX = """
CREATE INDEX relationship_version_story_source IF NOT EXISTS
FOR (version:RelationshipVersion) ON
    (version.story_id, version.source_id, version.relation_type)
"""

CREATE_CHARACTER = """
CREATE (p:Person {person_id: $person_id})
SET
    p.story_id     = $story_id,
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
WHERE coalesce(p.story_id, 'default') = $story_id
OPTIONAL MATCH (parent:Person)-[:FAMILY {relation: 'parent_of'}]->(p)
OPTIONAL MATCH (spouse:Person)-[:FAMILY {relation: 'spouse_of'}]-(p)
OPTIONAL MATCH (sibling:Person)-[:FAMILY {relation: 'sibling_of'}]-(p)
OPTIONAL MATCH (p)-[:FAMILY {relation: 'parent_of'}]->(child:Person)
OPTIONAL MATCH (p)-[:HAS_ATTRIBUTE]->(attribute:Attribute)
WHERE attribute IS NULL OR coalesce(attribute.temporal_migrated, false) = false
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

GET_PERSON_MERGE_STATE = """
MATCH (p:Person {person_id: $person_id})
RETURN p.merged_person_ids AS merged_person_ids
"""

FIND_PERSON_CANDIDATES_BY_NAME = """
MATCH (p:Person)
WHERE coalesce(p.story_id, 'default') = $story_id
  AND (p.name_lower = toLower($name)
   OR any(alias IN coalesce(p.aliases, []) WHERE toLower(alias) = toLower($name))
  )
OPTIONAL MATCH (parent:Person)-[:FAMILY {relation: 'parent_of'}]->(p)
OPTIONAL MATCH (spouse:Person)-[:FAMILY {relation: 'spouse_of'}]-(p)
OPTIONAL MATCH (sibling:Person)-[:FAMILY {relation: 'sibling_of'}]-(p)
OPTIONAL MATCH (p)-[:FAMILY {relation: 'parent_of'}]->(child:Person)
OPTIONAL MATCH (p)-[:HAS_ATTRIBUTE]->(attribute:Attribute)
WHERE attribute IS NULL OR coalesce(attribute.temporal_migrated, false) = false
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

FIND_PERSON_CANDIDATES_BY_FIRST_NAME = """
MATCH (p:Person)
WHERE coalesce(p.story_id, 'default') = $story_id
  AND ((p.name_lower = $first OR p.name_lower STARTS WITH $first + ' ')
   OR any(alias IN coalesce(p.aliases, []) WHERE (toLower(alias) = $first OR toLower(alias) STARTS WITH $first + ' '))
  )
OPTIONAL MATCH (parent:Person)-[:FAMILY {relation: 'parent_of'}]->(p)
OPTIONAL MATCH (spouse:Person)-[:FAMILY {relation: 'spouse_of'}]-(p)
OPTIONAL MATCH (sibling:Person)-[:FAMILY {relation: 'sibling_of'}]-(p)
OPTIONAL MATCH (p)-[:FAMILY {relation: 'parent_of'}]->(child:Person)
OPTIONAL MATCH (p)-[:HAS_ATTRIBUTE]->(attribute:Attribute)
WHERE attribute IS NULL OR coalesce(attribute.temporal_migrated, false) = false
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

LIST_NAMED_PERSONS = """
MATCH (p:Person)
WHERE p.name IS NOT NULL AND p.person_id IS NOT NULL
RETURN p.person_id AS person_id, p.name AS name,
       coalesce(p.story_id, 'default') AS story_id
"""

FIND_UNNAMED_PERSON_CANDIDATES = """
MATCH (p:Person)
WHERE coalesce(p.story_id, 'default') = $story_id
  AND (coalesce(p.placeholder, false) = true OR p.name IS NULL)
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
WHERE coalesce(p.story_id, 'default') = $story_id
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
  AND coalesce(parent.story_id, 'default') = $story_id
  AND coalesce(p.story_id, 'default') = $story_id
WITH p, collect(DISTINCT parent.person_id) AS matched_parent_ids
OPTIONAL MATCH (all_parent:Person)-[:FAMILY {relation: 'parent_of'}]->(p)
RETURN p, collect(DISTINCT all_parent.person_id) AS parent_ids,
       matched_parent_ids
ORDER BY p.person_id
"""

GET_ALL_UNNAMED_PERSONS = """
MATCH (p:Person)
WHERE coalesce(p.story_id, 'default') = $story_id
  AND (coalesce(p.placeholder, false) = true OR p.name IS NULL)
RETURN p, [] AS parent_ids, [] AS spouse_ids, [] AS sibling_ids,
       [] AS child_ids, [] AS younger_sibling_ids, [] AS older_sibling_ids,
       [] AS attributes
ORDER BY p.person_id
"""

GET_ALL_PERSONS_IDENTITY = """
MATCH (p:Person)
WHERE coalesce(p.story_id, 'default') = $story_id
RETURN p, [] AS parent_ids, [] AS spouse_ids, [] AS sibling_ids,
       [] AS child_ids, [] AS younger_sibling_ids, [] AS older_sibling_ids,
       [] AS attributes
ORDER BY p.person_id
"""

RENAME_PERSON = """
MATCH (p:Person {person_id: $person_id})
WITH p, p.name AS old_name,
     (p.name IS NULL OR p.name <> $name OR coalesce(p.placeholder, false)) AS changed
SET p.aliases = CASE
        WHEN old_name IS NULL OR toLower(old_name) = toLower($name)
          OR any(alias IN coalesce(p.aliases, []) WHERE toLower(alias) = toLower(old_name))
        THEN coalesce(p.aliases, [])
        ELSE coalesce(p.aliases, []) + old_name
    END,
    p.name = $name,
    p.name_lower = toLower($name),
    p.placeholder = false
RETURN p, changed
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
      AND old_sex_position <> $sex_position) AS sex_position_conflict,
     ((old_sex = 'unknown' AND $sex <> 'unknown')
      OR (old_birth_order IS NULL AND $birth_order IS NOT NULL)
      OR (old_sibling_position IS NULL AND $sibling_position IS NOT NULL)
      OR (old_sex_position IS NULL AND $sex_position IS NOT NULL)) AS changed
FOREACH (_ IN CASE WHEN old_sex = 'unknown' AND $sex <> 'unknown' THEN [1] ELSE [] END |
    SET p.sex = $sex)
FOREACH (_ IN CASE WHEN old_birth_order IS NULL AND $birth_order IS NOT NULL THEN [1] ELSE [] END |
    SET p.birth_order = $birth_order)
FOREACH (_ IN CASE WHEN old_sibling_position IS NULL AND $sibling_position IS NOT NULL THEN [1] ELSE [] END |
    SET p.sibling_position = $sibling_position)
FOREACH (_ IN CASE WHEN old_sex_position IS NULL AND $sex_position IS NOT NULL THEN [1] ELSE [] END |
    SET p.sex_position = $sex_position)
RETURN p, sex_conflict, birth_order_conflict,
       sibling_position_conflict, sex_position_conflict, changed
"""

ADD_PERSON_ALIAS = """
MATCH (p:Person {person_id: $person_id})
WITH p, NOT (
    (p.name IS NOT NULL AND toLower(p.name) = toLower($alias))
    OR any(value IN coalesce(p.aliases, [])
           WHERE toLower(value) = toLower($alias))
) AS changed
SET p.aliases = CASE
    WHEN p.name IS NOT NULL AND toLower(p.name) = toLower($alias) THEN coalesce(p.aliases, [])
    WHEN any(value IN coalesce(p.aliases, []) WHERE toLower(value) = toLower($alias)) THEN coalesce(p.aliases, [])
    ELSE coalesce(p.aliases, []) + $alias
END
RETURN p, changed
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
WITH p, old_sex, old_birth_order, old_sibling_position, old_sex_position,
     p.name AS old_name,
     (p.name IS NULL OR p.name <> $name OR coalesce(p.placeholder, false)
      OR (old_sex = 'unknown' AND $sex <> 'unknown')
      OR (old_birth_order IS NULL AND $birth_order IS NOT NULL)
      OR (old_sibling_position IS NULL AND $sibling_position IS NOT NULL)
      OR (old_sex_position IS NULL AND $sex_position IS NOT NULL)) AS changed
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
RETURN p, changed
"""

RECONCILE_CHILD_GROUP = """
MATCH (parent:Person)
WHERE parent.person_id IN $parent_ids
  AND coalesce(parent.story_id, 'default') = $story_id
WITH collect(parent) AS parents
WHERE size(parents) = size($parent_ids)
OPTIONAL MATCH (existing:Person)
WHERE existing.person_id IN [row IN $updates | row.person_id]
  AND coalesce(existing.story_id, 'default') = $story_id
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
WITH parents, existing_people,
     size($creations) > 0 OR any(row IN $updates WHERE
         any(p IN existing_people WHERE p.person_id = row.person_id AND (
             (coalesce(p.sex, 'unknown') = 'unknown' AND row.sex <> 'unknown')
             OR (p.birth_order IS NULL AND row.birth_order IS NOT NULL)
             OR (p.sibling_position IS NULL AND row.sibling_position IS NOT NULL)
             OR (p.sex_position IS NULL AND row.sex_position IS NOT NULL)
             OR any(parent IN parents WHERE NOT EXISTS {
                 MATCH (parent)-[:FAMILY {relation: 'parent_of'}]->(p)
             })
         ))
     ) AS changed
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
        story_id: $story_id,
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
RETURN size($updates) AS updated, size($creations) AS created, changed
"""

MARK_FAMILY_EDGE_MIGRATED = """
MATCH (source:Person {person_id: $source_id})-
      [edge:FAMILY {relation: $relation_type}]->
      (target:Person {person_id: $target_id})
SET edge.temporal_migrated = true,
    edge.temporal_migrated_relationship_id = $relationship_id
RETURN count(edge) AS marked
"""

GET_CONSOLIDATION_SNAPSHOT = """
MATCH (keep:Person {person_id: $keep_id})
MATCH (duplicate:Person {person_id: $duplicate_id})
OPTIONAL MATCH (keep)-[:HAS_ATTRIBUTE]->(ka:Attribute)
WHERE ka IS NULL OR coalesce(ka.temporal_migrated, false) = false
OPTIONAL MATCH (duplicate)-[:HAS_ATTRIBUTE]->(da:Attribute)
WHERE da IS NULL OR coalesce(da.temporal_migrated, false) = false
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

GET_CONSOLIDATION_ATTRIBUTE_VERSIONS = """
MATCH (person:Person)-[:HAS_ATTRIBUTE_VERSION]->(version:AttributeVersion)
WHERE person.person_id IN [$keep_id, $duplicate_id]
MATCH (start:TimelineEvent {event_id: version.valid_from_event_id})
OPTIONAL MATCH (end:TimelineEvent {event_id: version.valid_to_event_id})
RETURN person.person_id AS owner_id, properties(version) AS version,
       start.order_key AS from_order_key, end.order_key AS to_order_key
ORDER BY version.key_normalized, from_order_key, version.fact_id
"""

GET_CONSOLIDATION_RELATIONSHIP_VERSIONS = """
MATCH (version:RelationshipVersion)
WHERE version.source_id IN [$keep_id, $duplicate_id]
   OR version.target_id IN [$keep_id, $duplicate_id]
OPTIONAL MATCH (start:TimelineEvent {event_id: version.valid_from_event_id})
OPTIONAL MATCH (end:TimelineEvent {event_id: version.valid_to_event_id})
RETURN version, start.order_key AS from_order_key, end.order_key AS to_order_key
ORDER BY version.story_id, version.relationship_id
"""

REASSIGN_CONSOLIDATED_RELATIONSHIP_VERSIONS = """
MATCH (version:RelationshipVersion)
WHERE version.source_id = $duplicate_id OR version.target_id = $duplicate_id
OPTIONAL MATCH (old_source:Person)-[old_link:HAS_RELATIONSHIP_VERSION]->(version)
WITH version, old_source, old_link,
     CASE WHEN version.source_id = $duplicate_id THEN $keep_id
          ELSE version.source_id END AS replaced_source,
     CASE WHEN version.target_id = $duplicate_id THEN $keep_id
          ELSE version.target_id END AS replaced_target
WITH version, old_source, old_link,
     CASE WHEN version.target_kind = 'person'
               AND ((version.relation_category = 'family'
                     AND version.relation_type IN ['spouse_of', 'sibling_of', 'cousin_of', 'related_to'])
                    OR (version.relation_category = 'social'
                        AND version.relation_type IN ['friends_with', 'works_with']))
               AND replaced_source > replaced_target
          THEN replaced_target ELSE replaced_source END AS new_source,
     CASE WHEN version.target_kind = 'person'
               AND ((version.relation_category = 'family'
                     AND version.relation_type IN ['spouse_of', 'sibling_of', 'cousin_of', 'related_to'])
                    OR (version.relation_category = 'social'
                        AND version.relation_type IN ['friends_with', 'works_with']))
               AND replaced_source > replaced_target
          THEN replaced_source ELSE replaced_target END AS new_target
MATCH (source:Person {person_id: new_source})
FOREACH (_ IN CASE WHEN old_source <> source THEN [1] ELSE [] END |
    DELETE old_link)
FOREACH (_ IN CASE WHEN old_source <> source THEN [1] ELSE [] END |
    CREATE (source)-[:HAS_RELATIONSHIP_VERSION]->(version))
SET version.source_id = new_source,
    version.target_id = CASE WHEN version.target_kind = 'person'
                             THEN new_target ELSE null END,
    version.target_ref = CASE WHEN version.target_kind = 'person'
                              THEN new_target ELSE version.target_ref END
RETURN count(version) AS reassigned
"""

GET_CONSOLIDATION_ATTRIBUTE_STORIES = """
MATCH (person:Person)-[:HAS_ATTRIBUTE_VERSION]->(version:AttributeVersion)
WHERE person.person_id IN [$keep_id, $duplicate_id]
RETURN version.story_id AS story_id
UNION
MATCH (version:RelationshipVersion)
WHERE version.source_id IN [$keep_id, $duplicate_id]
   OR version.target_id IN [$keep_id, $duplicate_id]
RETURN version.story_id AS story_id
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
        WHEN original.relation IN ['spouse_of', 'sibling_of', 'cousin_of', 'related_to']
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
        WHEN original.relation IN ['spouse_of', 'sibling_of', 'cousin_of', 'related_to']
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
CALL (keep, duplicate) {
    MATCH (duplicate)-[original:HAS_ATTRIBUTE_VERSION]->(version:AttributeVersion)
    MERGE (keep)-[:HAS_ATTRIBUTE_VERSION]->(version)
    SET version.person_id = keep.person_id
    DELETE original
    RETURN count(*) AS attribute_version_count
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
# Event-ID temporal AttributeVersion facts
# ---------------------------------------------------------------------------

GET_ATTRIBUTE_VERSIONS_FOR_UPDATE = """
MATCH (person:Person {person_id: $person_id})
OPTIONAL MATCH (person)-[:HAS_ATTRIBUTE_VERSION]->(version:AttributeVersion)
OPTIONAL MATCH (start:TimelineEvent {event_id: version.valid_from_event_id})
OPTIONAL MATCH (end:TimelineEvent {event_id: version.valid_to_event_id})
RETURN person, version, start.order_key AS from_order_key,
       end.order_key AS to_order_key
ORDER BY from_order_key, version.fact_id
"""

CREATE_ATTRIBUTE_VERSION = """
MATCH (person:Person {person_id: $person_id})
CREATE (version:AttributeVersion {
    fact_id: $fact_id,
    person_id: $person_id,
    story_id: $story_id,
    key: $key,
    key_normalized: $key_normalized,
    value: $value,
    cardinality: $cardinality,
    valid_from_event_id: $valid_from_event_id,
    valid_to_event_id: $valid_to_event_id,
    provenance_event_id: $provenance_event_id,
    source_utterance: $source_utterance,
    legacy_attribute_element_id: $legacy_attribute_element_id,
    legacy_valid_from: $legacy_valid_from,
    legacy_valid_until: $legacy_valid_until,
    legacy_metadata_json: $legacy_metadata_json,
    legacy_link_metadata_json: $legacy_link_metadata_json,
    schema_version: 1
})
CREATE (person)-[:HAS_ATTRIBUTE_VERSION]->(version)
RETURN version
"""

UPDATE_ATTRIBUTE_VERSION = """
MATCH (version:AttributeVersion {fact_id: $fact_id, person_id: $person_id})
SET version.value = $value,
    version.valid_from_event_id = $valid_from_event_id,
    version.valid_to_event_id = $valid_to_event_id,
    version.last_corrected_at_event_id = CASE
        WHEN $correction_event_id IS NULL
        THEN version.last_corrected_at_event_id ELSE $correction_event_id END,
    version.correction_utterances = CASE
        WHEN $correction_utterance IS NULL OR $correction_utterance = ''
        THEN version.correction_utterances
        ELSE coalesce(version.correction_utterances, []) + $correction_utterance END
RETURN version
"""

GET_ATTRIBUTE_VERSION_BY_ID = """
MATCH (person:Person)-[:HAS_ATTRIBUTE_VERSION]->(version:AttributeVersion {
    fact_id: $fact_id
})
RETURN person.person_id AS person_id, version
"""

GET_ATTRIBUTE_VERSIONS_AT_EVENT = """
MATCH (target:TimelineEvent {story_id: $story_id, event_id: $event_id})
MATCH (person:Person)-[:HAS_ATTRIBUTE_VERSION]->(version:AttributeVersion {
    story_id: $story_id
})
MATCH (start:TimelineEvent {story_id: $story_id,
                            event_id: version.valid_from_event_id})
OPTIONAL MATCH (end:TimelineEvent {story_id: $story_id,
                                  event_id: version.valid_to_event_id})
WITH target, person, version, start, end
WHERE start.order_key <= target.order_key
  AND (end IS NULL OR target.order_key < end.order_key)
RETURN person.person_id AS person_id, version
ORDER BY person.person_id, version.key_normalized, version.value, version.fact_id
"""

GET_LEGACY_ATTRIBUTES_FOR_MIGRATION = """
MATCH (person:Person)-[link:HAS_ATTRIBUTE]->(attribute:Attribute)
WHERE coalesce(attribute.temporal_migrated, false) = false
RETURN elementId(attribute) AS attribute_element_id,
       elementId(link) AS link_element_id,
       person.person_id AS person_id,
       properties(attribute) AS attribute,
       properties(link) AS link
ORDER BY person.person_id, attribute_element_id
"""

MARK_LEGACY_ATTRIBUTE_MIGRATED = """
MATCH (attribute:Attribute)
WHERE elementId(attribute) = $attribute_element_id
SET attribute.temporal_migrated = true,
    attribute.temporal_migrated_fact_id = $fact_id,
    attribute.temporal_migrated_fact_ids = CASE
        WHEN $fact_id IN coalesce(attribute.temporal_migrated_fact_ids, [])
        THEN coalesce(attribute.temporal_migrated_fact_ids, [])
        ELSE coalesce(attribute.temporal_migrated_fact_ids, []) + $fact_id END
RETURN attribute
"""

VERIFY_ATTRIBUTE_VERSION_MIGRATION = """
OPTIONAL MATCH (legacy:Attribute)
WITH count(legacy) AS legacy_total,
     count(CASE WHEN coalesce(legacy.temporal_migrated, false) THEN 1 END)
       AS legacy_migrated
OPTIONAL MATCH (version:AttributeVersion)
RETURN legacy_total, legacy_migrated, count(version) AS version_total
"""


# ---------------------------------------------------------------------------
# Event-ID temporal RelationshipVersion facts
# ---------------------------------------------------------------------------

GET_RELATIONSHIP_VERSIONS_FOR_UPDATE = """
MATCH (source:Person {person_id: $source_id})
OPTIONAL MATCH (source)-[:HAS_RELATIONSHIP_VERSION]->(version:RelationshipVersion)
OPTIONAL MATCH (start:TimelineEvent {event_id: version.valid_from_event_id})
OPTIONAL MATCH (end:TimelineEvent {event_id: version.valid_to_event_id})
RETURN source, version, start.order_key AS from_order_key,
       end.order_key AS to_order_key
ORDER BY from_order_key, version.relationship_id
"""

GET_STORY_RELATIONSHIP_VERSIONS_FOR_UPDATE = """
MATCH (version:RelationshipVersion {story_id: $story_id})
OPTIONAL MATCH (start:TimelineEvent {event_id: version.valid_from_event_id})
OPTIONAL MATCH (end:TimelineEvent {event_id: version.valid_to_event_id})
RETURN version, start.order_key AS from_order_key, end.order_key AS to_order_key
ORDER BY from_order_key, version.relationship_id
"""

VALIDATE_RELATIONSHIP_ENDPOINTS = """
MATCH (source:Person {person_id: $source_id})
OPTIONAL MATCH (target:Person {person_id: $target_id})
RETURN source.exists_from AS source_exists_from,
       source.exists_until AS source_exists_until,
       CASE WHEN $target_kind = 'person' THEN target.person_id ELSE $target_ref END
         AS target_reference,
       target.exists_from AS target_exists_from,
       target.exists_until AS target_exists_until
"""

CREATE_RELATIONSHIP_VERSION = """
MATCH (source:Person {person_id: $source_id})
CREATE (version:RelationshipVersion {
    relationship_id: $relationship_id,
    story_id: $story_id,
    source_id: $source_id,
    target_id: $target_id,
    target_ref: $target_ref,
    target_kind: $target_kind,
    relation_type: $relation_type,
    relation_category: $relation_category,
    valid_from_event_id: $valid_from_event_id,
    valid_to_event_id: $valid_to_event_id,
    provenance_event_id: $provenance_event_id,
    source_utterance: $source_utterance,
    legacy_relationship_type: $legacy_relationship_type,
    legacy_element_id: $legacy_element_id,
    legacy_valid_from: $legacy_valid_from,
    legacy_valid_until: $legacy_valid_until,
    legacy_metadata_json: $legacy_metadata_json,
    schema_version: 1
})
CREATE (source)-[:HAS_RELATIONSHIP_VERSION]->(version)
RETURN version
"""

UPDATE_RELATIONSHIP_VERSION = """
MATCH (old_source:Person)-[link:HAS_RELATIONSHIP_VERSION]->
      (version:RelationshipVersion {relationship_id: $relationship_id})
MATCH (new_source:Person {person_id: $source_id})
FOREACH (_ IN CASE WHEN old_source <> new_source THEN [1] ELSE [] END |
    DELETE link)
FOREACH (_ IN CASE WHEN old_source <> new_source THEN [1] ELSE [] END |
    CREATE (new_source)-[:HAS_RELATIONSHIP_VERSION]->(version))
SET version.source_id = $source_id,
    version.target_id = $target_id,
    version.target_ref = $target_ref,
    version.target_kind = $target_kind,
    version.relation_type = $relation_type,
    version.relation_category = $relation_category,
    version.valid_from_event_id = $valid_from_event_id,
    version.valid_to_event_id = $valid_to_event_id,
    version.last_corrected_at_event_id = CASE
        WHEN $correction_event_id IS NULL THEN version.last_corrected_at_event_id
        ELSE $correction_event_id END,
    version.correction_utterances = CASE
        WHEN $correction_utterance IS NULL OR $correction_utterance = ''
        THEN version.correction_utterances
        ELSE coalesce(version.correction_utterances, []) + $correction_utterance END
RETURN version
"""

GET_RELATIONSHIP_VERSIONS_AT_EVENT = """
MATCH (target:TimelineEvent {story_id: $story_id, event_id: $event_id})
MATCH (version:RelationshipVersion {story_id: $story_id})
MATCH (start:TimelineEvent {story_id: $story_id,
                            event_id: version.valid_from_event_id})
OPTIONAL MATCH (end:TimelineEvent {story_id: $story_id,
                                  event_id: version.valid_to_event_id})
OPTIONAL MATCH (source:Person {person_id: version.source_id})
OPTIONAL MATCH (target_person:Person {person_id: version.target_id})
WITH target, version, start, end, source, target_person
WHERE start.order_key <= target.order_key
  AND (end IS NULL OR target.order_key < end.order_key)
RETURN version, source.name AS source_name,
       CASE WHEN version.target_kind = 'person' THEN target_person.name
            ELSE version.target_ref END AS target_name
ORDER BY version.relation_category, version.relation_type,
         version.source_id, version.target_ref, version.relationship_id
"""

GET_LEGACY_RELATIONSHIPS_FOR_MIGRATION = """
MATCH (source:Person)-[legacy:FAMILY|SOCIAL]->(target)
WHERE coalesce(legacy.temporal_migrated, false) = false
RETURN elementId(legacy) AS legacy_element_id, type(legacy) AS legacy_type,
       source.person_id AS source_id, labels(target) AS target_labels,
       target.person_id AS target_id, target.name AS target_name,
       properties(legacy) AS legacy
ORDER BY legacy_type, source_id, legacy_element_id
"""

MARK_LEGACY_RELATIONSHIP_MIGRATED = """
MATCH ()-[legacy:FAMILY|SOCIAL]->()
WHERE elementId(legacy) = $legacy_element_id
SET legacy.temporal_migrated = true,
    legacy.temporal_migrated_relationship_id = $relationship_id
RETURN legacy
"""

VERIFY_RELATIONSHIP_VERSION_MIGRATION = """
OPTIONAL MATCH ()-[legacy:FAMILY|SOCIAL]->()
WITH count(legacy) AS legacy_total,
     count(CASE WHEN coalesce(legacy.temporal_migrated, false) THEN 1 END)
       AS legacy_migrated
OPTIONAL MATCH (version:RelationshipVersion)
RETURN legacy_total, legacy_migrated, count(version) AS version_total
"""


# ---------------------------------------------------------------------------
# Family relationships (canonical direction, ID endpoints)
# ---------------------------------------------------------------------------

CREATE_FAMILY_EDGE = """
MATCH (a:Person {person_id: $source_id})
MATCH (b:Person {person_id: $target_id})
OPTIONAL MATCH (a)-[existing:FAMILY {relation: $relation}]->(b)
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
OPTIONAL MATCH (older)-[prior_order:SIBLING_ORDER {relation: 'older_than'}]->(younger)
WITH older, younger, sibling_source, sibling_target,
     collect(DISTINCT existing) AS existing_edges,
     collect(DISTINCT prior_order) AS existing_orders
WITH older, younger, sibling_source, sibling_target, existing_edges,
     size(existing_orders) = 0 OR size(existing_edges) = 0 AS changed
FOREACH (_ IN CASE WHEN size(existing_edges) = 0 THEN [1] ELSE [] END |
    CREATE (sibling_source)-[:FAMILY {
        relation: 'sibling_of', valid_from: $valid_from, valid_until: null
    }]->(sibling_target))
MERGE (older)-[r:SIBLING_ORDER {relation: 'older_than'}]->(younger)
ON CREATE SET r.valid_from = $valid_from,
              r.valid_until = null
RETURN type(r) AS rel_type, changed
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
WHERE coalesce(p.story_id, 'default') = $story_id
  AND coalesce(p.placeholder, false) = false
  AND (p.exists_from IS NULL OR p.exists_from <= $event_order)
  AND (p.exists_until IS NULL OR p.exists_until >= $event_order)

OPTIONAL MATCH (p)-[ro:FAMILY]->(o:Person)
WHERE coalesce(o.placeholder, false) = false
  AND coalesce(ro.temporal_migrated, false) = false
  AND (ro.valid_from IS NULL OR ro.valid_from <= $event_order)
  AND (ro.valid_until IS NULL OR ro.valid_until >= $event_order)
  AND (o.exists_from IS NULL OR o.exists_from <= $event_order)
  AND (o.exists_until IS NULL OR o.exists_until >= $event_order)

OPTIONAL MATCH (p)<-[ri:FAMILY]-(i:Person)
WHERE coalesce(i.placeholder, false) = false
  AND coalesce(ri.temporal_migrated, false) = false
  AND (ri.valid_from IS NULL OR ri.valid_from <= $event_order)
  AND (ri.valid_until IS NULL OR ri.valid_until >= $event_order)
  AND (i.exists_from IS NULL OR i.exists_from <= $event_order)
  AND (i.exists_until IS NULL OR i.exists_until >= $event_order)

OPTIONAL MATCH (p)-[rc:FAMILY {relation: 'parent_of'}]->(pc:Person)
WHERE (coalesce(pc.placeholder, false) = true OR pc.name IS NULL)
  AND coalesce(rc.temporal_migrated, false) = false
  AND (rc.valid_from IS NULL OR rc.valid_from <= $event_order)
  AND (pc.exists_from IS NULL OR pc.exists_from <= $event_order)
  AND (pc.exists_until IS NULL OR pc.exists_until >= $event_order)

OPTIONAL MATCH (p)-[:HAS_ATTRIBUTE]->(a:Attribute)
WHERE coalesce(a.temporal_migrated, false) = false
  AND (a.valid_from IS NULL OR a.valid_from <= $event_order)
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

CREATE_TIMELINE_STATE_CONSTRAINT = """
CREATE CONSTRAINT timeline_state_story_unique IF NOT EXISTS
FOR (state:TimelineState) REQUIRE state.story_id IS UNIQUE
"""

CREATE_TIMELINE_EVENT_ID_CONSTRAINT = """
CREATE CONSTRAINT timeline_event_id_unique IF NOT EXISTS
FOR (event:TimelineEvent) REQUIRE event.event_id IS UNIQUE
"""

CREATE_TIMELINE_ORDER_CONSTRAINT = """
CREATE CONSTRAINT timeline_story_order_unique IF NOT EXISTS
FOR (event:TimelineEvent) REQUIRE (event.story_id, event.order_key) IS UNIQUE
"""

LOCK_TIMELINE_STATE = """
MERGE (state:TimelineState {story_id: $story_id})
ON CREATE SET state.lock_version = 0, state.state_revision = 0
SET state.lock_version = coalesce(state.lock_version, 0) + 1
RETURN state
"""

BUMP_CHARACTER_MAP_REVISION = """
MATCH (state:TimelineState {story_id: $story_id})
SET state.state_revision = coalesce(state.state_revision, 0) + 1
RETURN state.state_revision AS state_revision
"""

GET_TIMELINE_EVENTS_FOR_UPDATE = """
MATCH (event:TimelineEvent {story_id: $story_id})
RETURN event, elementId(event) AS element_id
ORDER BY event.order_key ASC, event.event_id ASC
"""

GET_LEGACY_TIMELINE_EVENTS_FOR_UPDATE = """
MATCH (event:TimelineEvent)
WHERE event.story_id = $story_id OR event.story_id IS NULL
RETURN event, elementId(event) AS element_id
"""

MIGRATE_TIMELINE_EVENTS = """
UNWIND $events AS row
MATCH (event:TimelineEvent)
WHERE elementId(event) = row.element_id
SET event.story_id = coalesce(event.story_id, $story_id),
    event.event_id = row.event_id,
    event.order_key = coalesce(event.order_key, row.order_key),
    event.fact_order = coalesce(event.fact_order, event.event_order, row.fact_order),
    event.timeline_schema_version = 2
RETURN count(event) AS migrated
"""

SET_INITIAL_TIMELINE_CURSOR = """
MATCH (state:TimelineState {story_id: $story_id})
WITH state, state.active_event_id AS previous_event_id
SET state.active_event_id = coalesce(previous_event_id, $active_event_id),
    state.state_revision = coalesce(state.state_revision, 0) +
        CASE WHEN previous_event_id IS NULL AND $active_event_id IS NOT NULL
             THEN 1 ELSE 0 END
RETURN state
"""

TEMPORARILY_REKEY_TIMELINE_EVENTS = """
UNWIND $events AS row
MATCH (event:TimelineEvent {event_id: row.event_id, story_id: $story_id})
SET event.order_key = '~' + event.event_id
RETURN count(event) AS rekeyed
"""

FINALIZE_TIMELINE_EVENT_KEYS = """
UNWIND $events AS row
MATCH (event:TimelineEvent {event_id: row.event_id, story_id: $story_id})
SET event.order_key = row.order_key
RETURN count(event) AS rekeyed
"""

CREATE_TIMELINE_EVENT = """
MERGE (event:TimelineEvent {event_id: $event_id})
ON CREATE SET
    event.story_id = $story_id,
    event.order_key = $order_key,
    event.fact_order = $fact_order,
    event.event_order = $fact_order,
    event.description = $description,
    event.trigger_utterance = $trigger_utterance,
    event.story_date = $story_date,
    event.timeline_schema_version = 2
WITH event
WHERE event.story_id = $story_id
  AND event.order_key = $order_key
RETURN event
"""

SET_ACTIVE_TIMELINE_EVENT = """
MATCH (state:TimelineState {story_id: $story_id})
MATCH (event:TimelineEvent {story_id: $story_id, event_id: $event_id})
WITH state, event, state.active_event_id AS previous_event_id
SET state.active_event_id = event.event_id,
    state.state_revision = coalesce(state.state_revision, 0) +
        CASE WHEN previous_event_id IS NULL OR previous_event_id <> event.event_id
             THEN 1 ELSE 0 END
RETURN event, state.state_revision AS state_revision,
       previous_event_id IS NULL OR previous_event_id <> event.event_id AS changed
"""

GET_TIMELINE_STATE = """
MATCH (state:TimelineState {story_id: $story_id})
RETURN state
"""

GET_ALL_TIMELINE_EVENTS = """
MATCH (event:TimelineEvent {story_id: $story_id})
RETURN event AS e
ORDER BY event.order_key ASC, event.event_id ASC
"""

UPDATE_TIMELINE_EVENT_DESCRIPTION = """
MATCH (state:TimelineState {story_id: $story_id})
MATCH (event:TimelineEvent {story_id: $story_id, event_id: $event_id})
WITH state, event, coalesce(event.description, '') <> $description AS changed
SET event.description = $description,
    event.trigger_utterance = $trigger_utterance,
    state.state_revision = coalesce(state.state_revision, 0) +
        CASE WHEN changed THEN 1 ELSE 0 END
RETURN event, changed, state.state_revision AS state_revision
"""


# ---------------------------------------------------------------------------
# Visualization and context
# ---------------------------------------------------------------------------

GET_GRAPH_DATA = """
MATCH (p:Person)
WHERE coalesce(p.story_id, 'default') = $story_id
OPTIONAL MATCH (p)-[r:FAMILY|SOCIAL]->(target)
RETURN p, collect(DISTINCT {
    relation: r.relation,
    target_person_id: CASE WHEN target:Person THEN target.person_id ELSE null END,
    rel_type: type(r)
}) AS edges
"""

GET_CHARACTER_MAP_PERSONS = """
MATCH (person:Person)
RETURN person
ORDER BY person.person_id ASC
"""

GET_CHARACTER_MAP_SIBLING_ORDERS = """
MATCH (older:Person)-[ordering:SIBLING_ORDER {relation: 'older_than'}]->
      (younger:Person)
RETURN older.person_id AS older_person_id,
       younger.person_id AS younger_person_id,
       ordering.valid_from AS valid_from,
       ordering.valid_until AS valid_until
ORDER BY older_person_id, younger_person_id
"""

COUNT_UNMIGRATED_LEGACY_FAMILY = """
MATCH ()-[relationship:FAMILY]->()
WHERE coalesce(relationship.temporal_migrated, false) = false
RETURN count(relationship) AS relationship_count
"""

GET_CHARACTER_MAP_SNAPSHOT = """
OPTIONAL MATCH (state:TimelineState {story_id: $story_id})
CALL () {
    MATCH (event:TimelineEvent {story_id: $story_id})
    RETURN collect(properties(event)) AS events
}
CALL () {
    MATCH (person:Person)
    WHERE coalesce(person.story_id, 'default') = $story_id
    RETURN collect(properties(person)) AS people
}
CALL () {
    MATCH (version:RelationshipVersion {story_id: $story_id})
    RETURN collect(properties(version)) AS relationship_versions
}
CALL () {
    MATCH (older:Person)-[ordering:SIBLING_ORDER {relation: 'older_than'}]->
          (younger:Person)
    WHERE coalesce(older.story_id, 'default') = $story_id
      AND coalesce(younger.story_id, 'default') = $story_id
    RETURN collect({
        older_person_id: older.person_id,
        younger_person_id: younger.person_id,
        valid_from: ordering.valid_from,
        valid_until: ordering.valid_until
    }) AS sibling_orders
}
CALL () {
    OPTIONAL MATCH (source:Person)-[relationship:FAMILY]->(target:Person)
    WHERE coalesce(source.story_id, 'default') = $story_id
      AND coalesce(target.story_id, 'default') = $story_id
      AND coalesce(relationship.temporal_migrated, false) = false
    RETURN count(relationship) AS unmigrated_legacy_family_count
}
RETURN properties(state) AS state, events, people,
       relationship_versions, sibling_orders,
       unmigrated_legacy_family_count
"""

GET_ALL_CONTEXT = """
MATCH (p:Person)
WHERE coalesce(p.story_id, 'default') = $story_id
  AND coalesce(p.placeholder, false) = false AND p.name IS NOT NULL
OPTIONAL MATCH (p)-[r:FAMILY]->(other:Person)
WHERE coalesce(other.placeholder, false) = false
OPTIONAL MATCH (p)-[:HAS_ATTRIBUTE]->(a:Attribute)
WHERE a IS NULL OR coalesce(a.temporal_migrated, false) = false
RETURN p.person_id AS person_id,
       p.name AS name,
       collect(DISTINCT {relation: r.relation, target: other.name}) AS relations,
       collect(DISTINCT {key: a.key, value: a.value}) AS attributes
"""

GET_IDENTITY_CONTEXT = """
MATCH (p:Person)
WHERE coalesce(p.story_id, 'default') = $story_id
OPTIONAL MATCH (parent:Person)-[:FAMILY {relation: 'parent_of'}]->(p)
OPTIONAL MATCH (spouse:Person)-[:FAMILY {relation: 'spouse_of'}]-(p)
OPTIONAL MATCH (sibling:Person)-[:FAMILY {relation: 'sibling_of'}]-(p)
OPTIONAL MATCH (p)-[:HAS_ATTRIBUTE]->(attribute:Attribute)
WHERE attribute IS NULL OR coalesce(attribute.temporal_migrated, false) = false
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
