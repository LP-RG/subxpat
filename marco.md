Two reviewers landed with heavy claims; the other two died on the provider 403. Verifying the blockers myself before I report them as fact.Fan-out finished: **2 of 4 reviewers completed, 2 died on the provider** (`HTTP 403: The OpenCode Go subscription for this API key's workspace has ended` — that's the provider-pool key, not the task; worth checking `~/.hermes/tools/provider-pool/poolclient.py` / that subscription, since it will keep killing delegation).

I re-ran every blocker they claimed myself before reporting it. Verdict: most hold, two are overstated.

## New, independently verified (added to my earlier report)

| Sev | Finding | My verification |
|---|---|---|
| **high** | `Graph.__init__` keys components by `type(c).__name__`, but `Min_Weight`/`Max_Weight` are both `Weight` → they collapse onto one `'Weight'` key and later ones overwrite it (`graph.py:84`) | ran it: `keys=['Topology','Types','Weight','Subgraph']`, `Weight.object={'a': 0}` from `weight=1, max_weight=5, min_weight=0` — real weight silently replaced by min_weight. Latent today (nothing outside `graph/` sets those extras), but `_extract_extras` can never re-inherit them |
| **high** | `CustomComponent.__init__` calls `super.__init__(...)` (class, not proxy) → extra-component feature is dead code | ran it: `TypeError: descriptor '__init__' requires a 'super' object but received a 'dict'` |
| **high** | Re-applying a component raises `RuntimeError: Base component Weight already present`, because copying a graph whose nodes carry that extra triggers `_add_automatic_component` (`graph.py:285`) | ran it: `g.with_base_component(Weight(...))` twice → `RuntimeError`; same for `Subgraph` on nodes with `in_subgraph` |
| **blocker** | Z3 **func** encoders crash on any `Min`/`Max` global task: `list(global_task_operands)` over a str (Z3Solver.py:317) | reproduced: `Z3FuncIntSolver.encoder.encode((g,), out, Max('maximize'), {...})` → `KeyError: 'maximize'`. Default encoding *is* `Z3FuncBitVec` |
| **blocker** | `QbfSolver.solve_forall/solve_optimize/solve_optimize_forall` never got the new `global_targets_mapping` param → `TypeError` from `Solver.solve` | confirmed signatures: Qbf 3 params, Solver 4 |
| **blocker** | `QbfSolver.process_node` still does `getattr(n, "operands", [])` (QbfSolver.py:546) while nodes no longer have `operands` | `hasattr(Not('n'),'operands') == False` → every And/Or/Sum encodes with **no** operands (silently wrong CNF) |
| **high** | `Solver._pop_global_tasks` rebuilds the constraints graph and **drops `IO`/`Parameter`** | ran it: `before=['Constraints','IO','Subgraph','Topology','Types','Weight'] → after=['Constraints','Subgraph','Topology','Types','Weight']` |
| **medium** | `Topology(Component, OrderedDiGraph)` is a fake IS-A: nx state uninitialised | `len(topology)` → `TypeError: object of type '_CachedPropertyResetterNode' has no len()` |
| **medium** | `Graph.__eq__` no longer compares weights/values; no `__hash__`; `graph == 5` raises `AttributeError` | ran it: two graphs with weight 1 vs 99 compare **equal**; `g == 5` → `AttributeError` |
| **medium** | `Constraints` deep-copies its nodes → they are not the graph's nodes | ran it: `constraints[0] is graph['k']` → `False` |
| **medium** | Debug writer on the production path: `print_results` → `print_results_in_file` appends to `./data.txt` and indexes `sys.argv[1]` (`xplore.py:631,642-651`) | `data.txt` (8 KB) was created in the worktree by my runs; raises `IndexError` for any non-CLI use |

Speed numbers they measured match mine (graph copy 11.8 ms @500 nodes vs dev 1.12 ms; `Topology.operands` ~0.9 µs/call vs 0.13 µs attribute; `get_predecessors` O(k²) sort key; `synch_nodes` O(|c|·|n|) linear scans) — consistent with my end-to-end 5.1× extraction slowdown.

## Claims I could not confirm / had to correct

- **"the labelling and subgraph-extraction steps of the main pipeline cannot run"** — false as stated. My executed runs of `adder_i10_o6` and `mul_i8_o8` with `--subxpat` completed and produced **results identical to dev** (area 32.851 / error 4 / 6 iterations; mul8: same 29 iterations, same 33-node subgraph). The `RuntimeError` only fires when you add the same component to a graph that already carries that extra, which the normal pipeline doesn't do. Real trap, narrower blast radius.
- **"every downstream consumer reads the wrong weights"** (Min/Max collapse) — overstated: no current consumer uses `max_weight`/`min_weight`. It's a latent model defect, not a live mis-computation.
- Their `KeyError 'e'` vs my `KeyError 'maximize'` — same bug, different node names; the mechanism (str being `list()`-ed then looked up in `updated_names`) is confirmed.

## Net picture

The branch is a genuine, mostly-working port — it runs the real pipeline and reproduces dev's results — but it is **not mergeable yet**: 3 solver blockers (Z3Func optimize, QBF arity, QBF operands), 2 silent-data defects (component key collapse, `_pop_global_tasks` losing IO/Parameter), the graph-copy/accessor speed regressions (5× extraction, 6–10× copies), the fake `Topology` inheritance, plus the smaller items from my earlier message (bare `raise`, duplicate-node acceptance feeding duplicated solver constraints, dead mode 6, stub mode 1, `'python3'` child scripts).

Want me to turn this into a triaged issue list on #190/#202 (one issue per verified defect, with the repro scripts I used), or start fixing the three blockers on the branch?