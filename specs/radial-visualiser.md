# Radial visualiser

Replaces the admin's React visualiser with the community hierarchy drawn as a radial tree. The centre node sits in the middle, communities sit on rings by depth, and entities sit on the outer ring. Everything down to the colour groups is always drawn. Below that, every community draws the same share of its children (biggest first), with the share as large as it can be while the whole drawing stays within 3000 nodes. Small projects are drawn in full. Each node takes the colour of its top community group, and a legend lists the groups. It is the "Summarise up" frame of the Sherpa demo GIF, made interactive. Clicking a node (or a legend entry) opens its description in a box on the right. Double-clicking a community zooms in on it: the tree is redrawn as if that community were the root and everything outside it is dropped. A "Zoom out" button, double-clicking the centre or empty space, and a breadcrumb go back up. The Django view works out the layout on each request and the page only draws it. This builds on `graph-export.md` (it reads the graph through `serialize_graph`). The prebuilt React bundle, its template and the code that fed it are deleted.

## Goals

- The existing "Visualise" links (on the project change page and in the project list) open the radial view at the same URL, `/admin/indexer/project/<id>/visualise/`
- No file, template or field that only served the React visualiser is left in the repo
- Every node in the drawn tree is coloured by its group. There are at most 6 coloured groups, every other group is grey, and the legend lists each coloured group with its entity count, plus "Other" when needed
- Clicking any node opens a box on the right with its name, type, level, entity count (communities only) and description, and rings the node
- Double-clicking a community redraws the tree with that community at the centre, laid out as if it were the root, and opens its description
- A "Zoom out" button, double-clicking the centre and double-clicking empty space each go up one level. The breadcrumb jumps to any level above
- Clicking or double-clicking a legend entry does the same as on that group's community. Hovering a legend entry fades every other group
- The centre, every community above the groups and every group are always drawn, so every legend entry shows in the drawing
- At most 3000 nodes are drawn at once (unless the centre alone has more children). When some are left out, every community below the groups keeps the same share of its children, the page says so, and the description box says how many children each community shows
- The centre's own children are always drawn in full, so double-clicking a community shows all of its children
- The data request runs a fixed number of queries (the three from `serialize_graph`), whatever the project's size, and makes no LLM calls

## Out of scope

- **Keeping the React explorer anywhere.** Its source isn't in this repo, so it can't be kept up to date. It's deleted, not hidden behind a flag
- **Changing the project API.** `ProjectSerializer` still backs `indexer/views.py`, so it stays. Only its bundle-only `description_summary` field goes
- **Reference edges.** Only parent/child (`contains`) edges are drawn. Call and reference edges made the GIF's first two frames, which this view doesn't have
- **The GIF's other steps.** No raw force layout, no cluster discs, no layout animation and no crawl path
- **Free zoom and pan.** There's no scroll-to-zoom, drag-to-pan or camera zoom. You get closer by double-clicking a community, which redraws the tree around it
- **Saving the view in the URL.** Reloading the page goes back to the project's centre. Browser back doesn't step through the breadcrumb
- **Caching layouts.** The layout is worked out on each request. This is fine up to the 60k-node transformers export (see Scale)
- **Search, filters and a GIF or PNG export**

## Layout

```
indexer/
  admin.py                                   # visualise_view rewritten, + visualise_data_view
  serializers.py                             # - EntitySerializer.description_summary
  model_utils/
    radial_layout.py                         # new: radial_layout
  static/indexer/
    admin-visualiser.js                      # deleted (prebuilt React bundle)
    visualiser.js                            # new: plain JS, no build step, no packages
  templates/admin/indexer/project/
    change_form.html                         # unchanged: its "Visualise" link keeps working
    visualise.html                           # rewritten: page shell for the radial view
  tests/
    test_radial_layout.py                    # new
```

`admin-visualiser.js` has uncommitted changes on this branch. Deleting it throws them away, which is fine because the file is going.

## Data model

No new models, fields or migrations. No new packages.

## Layout function (`indexer/model_utils/radial_layout.py`)

```python
MAX_NODES = 3000
MAX_COLOURED_GROUPS = 6
MIN_GROUPS = 4
GROUP_GAP = 0.06  # share of the circle left as gaps between groups
LEAF_RADIUS = 0.92
INNER_RADIUS = 0.72


def radial_layout(project: Project, centre_id: Optional[int] = None, max_nodes: int = MAX_NODES) -> Dict[str, Any]: ...
```

Works on the tree of `contains` edges from `serialize_graph(project)`, so pass-through chains are already collapsed. A **leaf** is a node with no `contains` children (level-0 entities, file nodes and folder nodes). A **community** is any other node.

1. **Find the centre.** If `centre_id` is given, it must be a node key in the graph with children, or the function raises `Entity.DoesNotExist`. If not given, use the project's `Entity.Type.ROOT` node. If the project has none (indexed before the root node existed), use a made-up centre with `id` `None`, the project's name, and every node with no parent as its children
2. **Walk the subtree** under the centre. Record each node's depth (centre is 0), parent, and `leaf_count`: the number of leaves under it in the full subtree, whether drawn or not
3. **Pick groups.** Start with the centre's children. While there are fewer than `MIN_GROUPS` groups and at least one group is a community, replace the group with the most leaves by its children, and add it to the **full** set (which starts as just the centre). Sort groups by `leaf_count` descending, then by name. The first `MAX_COLOURED_GROUPS` get colour indexes 0 to 5. The rest are "other" (index `None`). Every node under a group gets that group's index. The centre and any community above the groups (split while picking) get `None`
4. **Scale the children.** Rank each node's children by `leaf_count` descending, then by name. For a share `s` between 0 and 1, a node in the full set keeps all its children, and any other community keeps its first `max(1, ceil(len(children) * s))`. Starting from the centre, this gives the drawn tree. If the whole subtree fits in `max_nodes`, `s` is 1. Otherwise `s` is the largest share whose drawn tree has at most `max_nodes` nodes, found with 20 rounds of binary search (the count only grows with `s`). Biggest first means child communities win over single entities, and no randomness means the same request always draws the same picture. Example: at django's root `s` comes out at 0.23 (2,836 of 16,499 nodes), and at transformers' root 0.17 (2,978 of 50,817)
5. **Order the ring.** The ring is every drawn leaf. Order it depth-first over drawn children from the centre. At each node, visit children sorted by (community after leaf, name), the same order as the GIF script
6. **Angles.** Ring nodes (drawn leaves) are spaced evenly around the circle, starting at the top (`pi / 2`) and going clockwise. Between two ring nodes of different groups, add a gap of `2 * pi * GROUP_GAP / number_of_groups`. Every other node sits at the mean angle of its kept children
7. **Radii.** Ring nodes sit at `LEAF_RADIUS`. Any other node at depth `d` sits at `INNER_RADIUS * d / H`, where `H` is the largest depth of a drawn node that isn't on the ring. The centre sits at `(0, 0)`. For the Sherpa root this gives rings at 0.24, 0.48 and 0.72, close to the GIF
8. **Breadcrumb.** Walk parents from the centre up to the top of the graph and reverse the list

Returns:

```json
{
  "centre": 530,
  "breadcrumb": [
    {"id": 601, "name": "Sherpa", "level": 4},
    {"id": 530, "name": "Code Indexing, Query, and Project API System", "level": 3}
  ],
  "node_total": 340,
  "node_shown": 340,
  "share": 1.0,
  "groups": [
    {"index": 0, "node": 512, "name": "Project indexing and LSP reference infrastructure", "leaf_count": 84}
  ],
  "other": {"group_count": 8, "leaf_count": 113},
  "nodes": [
    {"id": 412, "parent": 512, "name": "partition_wise_rollup", "type": "function", "level": 0,
     "description": "Rolls entities up into communities level by level", "depth": 4, "x": 0.31, "y": -0.86,
     "group": 0, "other": false, "leaf_count": 1, "is_leaf": true, "hidden_children": 0}
  ]
}
```

- `other` is `null` when every group is coloured
- `node_total` counts the centre and everything under it, `node_shown` the drawn nodes, and `share` is `s` rounded to 4 decimals
- `is_leaf` is `true` for nodes with no children. `hidden_children` is how many of the node's children aren't drawn
- A node's `other` is `true` when it sits in a group past the first six. Its `group` is then `null`, the same as the centre and the communities above the groups, so the flag is what tells the page to draw it grey (`MUTED`) rather than dark (`INK2`)
- `nodes` holds the centre, then every kept node. The centre's `parent` is `null`. `x` and `y` are rounded to 4 decimals
- Node ids are integers here (not strings as in `serialize_graph`), because the JS compares them with `===` against `centre` and `parent`

## Admin views (`indexer/admin.py`)

`ProjectAdmin.get_urls` has two URLs, both wrapped in `admin_site.admin_view`, and both raising `PermissionDenied` without view permission on the project, as `visualise_view` does today:

- `<int:object_id>/visualise/` → `visualise_view`, still named `indexer_project_visualise` so `visualise_link` and `change_form.html` don't change. Fetch the project with `get_object_or_404(Project, pk=object_id)`. The `Prefetch` setup and the `ProjectSerializer` call go. Render `visualise.html` with the current `opts`, `original` and `title` context and `data_url`, the URL of the data view. The `entity_admin_url` and `visualiser_data` context keys go. It makes no graph queries itself
- `<int:object_id>/visualise/data/` → `visualise_data_view`, named `indexer_project_visualise_data`. Reads the optional `?root=<entity id>` and returns `JsonResponse(radial_layout(project, centre_id))`. A `root` that isn't an integer returns 400. `Entity.DoesNotExist` returns 404

Remove the now unused `Prefetch`, `Reference` (if nothing else uses it) and `ProjectSerializer` imports from `admin.py`.

## Serializer cleanup (`indexer/serializers.py`)

Delete `EntitySerializer.description_summary`, its comment and its entry in `fields`. The comment says it only exists for the prebuilt bundle, which this spec deletes.

## Page (`visualise.html` and `visualiser.js`)

`visualise.html` is rewritten. It keeps its current breadcrumbs block and drops the React styles, the `visualiser-help` paragraph, `#visualiser-root` and the bundle script. It lays out:

```
┌ breadcrumb: Sherpa › Code Indexing, Query… ─────────────────┬──────────────────┐
│ note (only when some nodes are left out)                    │ description box  │
│                                                             │ (320px, hidden   │
│                   SVG radial tree                           │  until a click)  │
│                                                             │                  │
├─ legend: ● group name (84)   ● group name (61)   ● Other …  │                  │
└─────────────────────────────────────────────────────────────┴──────────────────┘
```

It passes `data_url` to the JS with `json_script` and loads `visualiser.js`. The JS is plain ES2020 with no packages, and draws into one `<svg>` with `viewBox="-1.1 -1.1 2.2 2.2"`.

**Colours** (from the GIF):

```js
const SERIES = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300"];
const INK = "#0b0b0b";      // centre node
const INK2 = "#52514e";     // communities above the groups
const MUTED = "#a3a29c";    // "other" groups, and edges from the centre
const SURFACE = "#fcfcfb";  // background and node outlines
```

**Drawing.**

- One `<line>` per kept node from its parent, coloured by the child's group (or `MUTED` from the centre), stroke width 0.003, opacity 0.55
- One `<circle>` per node. Radius: centre 0.022, depth 1 0.016, depth 2 0.013, depth 3 and below 0.009, leaves 0.006 (by `is_leaf`). Fill is `SERIES[group]`, or `MUTED` when the group is `None`, with the overrides above for the centre and communities above the groups. Stroke `SURFACE`, width 0.002
- Each circle has a `<title>` with its name, for the browser's own hover tooltip
- Edges are drawn first, then nodes from smallest to largest, so big nodes stay on top
- When `node_shown < node_total`, the note reads `Showing 2,836 of 16,499 nodes: each community draws only its biggest children. Double-click a community to see more of it.`

**Clicking a node** opens the description box on it. Any node except the centre also gets a 0.004-wide `#e34948` ring, so it's clear which dot was clicked. The box shows:
- the name as a heading
- `function · L0`, or `Community · L2` for `higher_level_entity`, `Root` for the root node, and `file · L1` and `folder · L1` for those types
- `84 entities` from `leaf_count`, for communities only
- `showing 8 of 20 children` when `hidden_children` is above 0
- the description, with line breaks kept

Clicking empty space, the box's close button or pressing Escape closes the box and removes the ring.

**Zooming in.** Double-clicking a community other than the centre fetches `data_url?root=<id>` and redraws everything (tree, legend, breadcrumb and note) with that community as the centre. The server lays it out as if it were the root, so nothing outside its subtree is drawn. The description box then opens on the new centre. Double-clicking an entity does nothing more than a click.

**Zooming out.** Each of these goes up one level, to the centre's parent (the second-to-last breadcrumb item, or no `?root` when that's the first item):
- the `↑ Zoom out` button left of the breadcrumb (an admin `button`, disabled when the centre is the top of the graph)
- double-clicking the centre
- double-clicking empty space

Clicking a breadcrumb item jumps straight to that level.

The browser fires `click` twice before `dblclick`. The page waits 220ms after a click (on the SVG or a legend entry) and drops it if a double-click arrives, so a double-click doesn't first open and ring the node.

**Legend.**

- One entry per coloured group: a dot in its colour, its name and `(leaf_count)`. Then `Other (8 groups, 113 entities)` in `MUTED` when `other` isn't `null`
- Hovering an entry sets every node and edge outside that group to opacity 0.12, and leaving the entry undoes it
- Clicking an entry behaves like clicking that group's node, and double-clicking it zooms in on that group. The "Other" entry fades the coloured groups on hover and does nothing on click

While a request is in flight the SVG drops to opacity 0.5. On a failed request, the sample-note line shows `Could not load the graph (<status>)` and the current drawing stays.

## Scale

`serialize_graph` loads the whole project for every request, including drill-down requests. Scaling caps the drawing at 3000 nodes. With descriptions included, the root payload is about 1.6 MB for django and 1.7 MB for transformers, and working out the layout (binary search included) takes under 0.1 seconds for both (the rest is `serialize_graph`). The check is the transformers export (about 60k nodes, 6 L3 communities): the data request for its root must finish in under 5 seconds on a dev machine. If it doesn't, drop `description` from `nodes` and fetch it on click. Don't add caching.

## Tests

Keep tests minimal. Use `TestCase` and no LLM patches. Build the entities and child links by hand, as `test_graph_export.py` does.

`indexer/tests/test_radial_layout.py`:

1. **`test_radial_layout_groups_and_positions`.** Set up a project with a ROOT node, two L3 communities `Indexing` and `Query`, and under them five L2 communities (3 under `Indexing`, 2 under `Query`). Each L2 has two to four level-0 functions. Call `radial_layout(project)`. Expect:
   - `centre` is the ROOT node, `breadcrumb` is just the ROOT node
   - everything is drawn: `node_total` and `node_shown` are 22, `share` is 1, and no node has hidden children
   - `Indexing` (the bigger L3) was split and then splitting stopped at four groups, so `groups` are `Query` and `Indexing`'s three L2s, sorted by `leaf_count` descending, with indexes 0 to 3, and `other` is `None`
   - `Indexing` has group `None`. `Query`, its two L2s and their functions all share `Query`'s group, and every other function has its L2's group
   - every function is at distance 0.92 (±0.001) from `(0, 0)`, the L3s at 0.36 and the L2s at 0.72
   - each L2's angle is the mean of its functions' angles
2. **`test_radial_layout_scales_children_and_recentres`.** On the same setup:
   - `radial_layout(project, max_nodes=15)` draws at most 15 of 22 nodes with `share` below 1, and gives the same result twice
   - ROOT, `Indexing` and all four groups are drawn, and every drawn node's parent is drawn
   - `Parse` has `hidden_children` 2 and draws `parse_0` and `parse_1` (all four tie on size, so name decides). `Query` draws `Agent`, its bigger L2
   - `radial_layout(project, centre_id=parse.id, max_nodes=2)` still draws all four of `Parse`'s functions, with a breadcrumb of ROOT, `Indexing`, `Parse`
   - a level-0 function id as `centre_id` raises `Entity.DoesNotExist`

The JS has no automated tests. Check it by hand (acceptance criteria 4 and 5).

## Acceptance criteria

1. `manage.py test indexer` passes, including the two new tests
2. `manage.py check` passes and `manage.py makemigrations --check` is clean
3. `grep -rn --exclude-dir=migrations "admin-visualiser\|description_summary\|visualiser-root" indexer/` finds nothing (old migrations still name the long-gone `description_summary` field)
4. Click "Visualise" on the Sherpa project page (the project behind `Chibuzor-IN-sherpa-a8ec5db-v2.graph.json`). It looks like the GIF's "Summarise up" frame: six coloured groups and a legend of six entries. Then:
   - clicking `partition_wise_rollup` opens its description and rings it, without redrawing
   - double-clicking `Project indexing and LSP reference infrastructure` redraws with it at the centre (only its subtree, with its own groups and legend) and opens its description
   - `↑ Zoom out` then goes up to `Code Indexing, Query, and Project API System`, and double-clicking empty space goes up again to the root, where the button is disabled
   - clicking a legend entry opens that group's description, and hovering one fades the other groups
5. Open the visualiser for a large indexed project (django or transformers). The note shows, every legend group is in the drawing, the data request finishes in under 5 seconds, and double-clicking a community shows all of its children
