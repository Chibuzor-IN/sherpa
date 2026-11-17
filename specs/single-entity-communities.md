# Single-entity communities

A community with only one entity in it no longer costs an LLM call. `Project.parse_partition` copies the child's name, description and description summary onto the community. A new `Entity.is_single_entity_community()` method returns whether a community has exactly one child. This builds on `file-nodes.md` and changes nothing in it.

Single-entity communities come up at every level:

- In the nesting rollup (level 0 to 1), every top-level function, class, interface, struct or type with nothing nested inside it, and every file with only one top-level variable
- In the Leiden rollup (level 1 and up), every node that Leiden puts in a community by itself

## Goals

- `parse_partition` never calls `LLM.summarise_community` for a partition of one entity
- A single-entity community has the same `name`, `description` and `description_summary` as its child
- `Entity.is_single_entity_community()` returns `True` for a single-entity community and `False` for everything else
- Communities with two or more entities are built exactly as they are today

## Out of scope

- **Reference summaries between communities.** `generate_references_for_higher_level_entity` still makes one `summarise_reference_list_between_concepts` call per neighbouring community, including for single-entity communities. A separate spec handles that
- **Skipping the wrapper entity.** Every entity still gets a parent at the next level, so each level stays a full graph and file node links keep working
- **Using the helper anywhere else.** The query agent and the visualiser treat single-entity communities like any other community for now
- **Updating existing projects.** No data migration. Their old single-entity communities keep the names and descriptions the LLM wrote. Index the project again to get the copied ones
- **New logging.** The helper is enough to count the calls saved (see acceptance criteria)

## Layout

```
indexer/
  models.py                          # parse_partition skips the LLM for one entity, + Entity.is_single_entity_community
  tests/
    test_single_entity_communities.py  # new
```

## Data model

No new models, fields or migrations.

## Building a community (`indexer/models.py`)

`Project.parse_partition(entity_ids, level, community_name_override=None, child_entities_override=None)` changes like this:

1. If `len(entity_ids) == 1`:
   - load that one entity (the child)
   - `name = community_name_override or child.name`
   - `description = child.description`, `description_summary = child.description_summary`
   - don't load the partition's references, don't build the description text, and don't call `LLM.summarise_community`
2. Otherwise, do what it does today: build the description from the entities and the references between them, then call `LLM.summarise_community`
3. In both cases, `get_or_create` the community at `level + 1` with type `HIGHER_LEVEL_ENTITY`, then set `child_entities` (`child_entities_override` or the partition entities), as today

Copy each field to the same field. Don't fill both from `description`, because a file node has a long `description` (the template) and a short `description_summary`, and a file node can be alone in a level-2 community.

`get_or_create` stays. On an incremental update, `nesting_wise_rollup` calls `parse_partition` again for untouched top-level functions and classes. The copied fields are always the same, so `get_or_create` finds the existing single-entity community and doesn't add a duplicate.

In the nesting rollup, `entity_ids` is the parent plus its top-level nested entities, so it has length 1 only when nothing is nested inside the parent. In that case `child_entities_override` is also just the parent, so the community has exactly one child.

Cost: one query per single-entity community and no LLM calls, instead of one LLM call plus the reference query.

## Recognising one (`indexer/models.py`)

```python
class Entity(models.Model):
    def is_single_entity_community(self) -> bool: ...
```

- Returns `True` when `type` is `Entity.Type.HIGHER_LEVEL_ENTITY` and `child_entities.count() == 1`
- Returns `False` for level-0 entities, file nodes and communities with two or more children
- One query per call. It doesn't depend on how the community was named, so it also finds the single-entity communities in projects indexed before this change

## Tests

Keep tests minimal. Use `TransactionTestCase` and `async_to_sync(project.parse_partition)`, as `test_incremental_update.py` does, since `parse_partition` is async.

`indexer/tests/test_single_entity_communities.py`. Setup: a project with level-0 functions `top_level_func` and `helper` in `update_test.py`, each with `description="Description of <name>"` and `description_summary="Summary of <name>"`.

1. **`test_single_entity_partition_skips_llm`.** Patch `indexer.llm.LLM.summarise_community` with an `AsyncMock`. Call `parse_partition([top_level_func.id], 0)` twice. Expect:
   - the mock was never called
   - both calls return the same entity (no duplicate)
   - it is at level 1, named `top_level_func`, with `description == "Description of top_level_func"` and `description_summary == "Summary of top_level_func"`
   - its only child is `top_level_func`, and `is_single_entity_community()` is `True`
2. **`test_multi_entity_partition_calls_llm`.** Patch `LLM.summarise_community` to return `("Helpers", "Helper functions")`. Call `parse_partition([top_level_func.id, helper.id], 0)`. Expect the mock was called once, the community is named `Helpers`, and `is_single_entity_community()` is `False`. `top_level_func.is_single_entity_community()` is also `False`

The existing tests in `test_entity.py`, `test_file_nodes.py` and `test_incremental_update.py` still pass.

## Acceptance criteria

1. `manage.py test indexer` passes, including the two new tests
2. `manage.py check` passes and `manage.py makemigrations --check` is clean
3. Index a sample project from scratch. The number of `summarise_community` calls drops by the number of higher-level entities where `is_single_entity_community()` is `True`, and every one of those has the same `name`, `description` and `description_summary` as its child
