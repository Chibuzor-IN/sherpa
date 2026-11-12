//! Python bindings for stack-graph based reference resolution.
//!
//! One `ProjectGraph` holds the stack graph for a whole project. Files are added with
//! `index_file`; references and definitions are then resolved on demand.
//!
//! Resolution stitches paths directly over graph edges (`GraphEdgeCandidates`) using a
//! fresh `PartialPaths` arena per batch. We deliberately do not keep a long-lived partial
//! path database: its arena never shrinks, and resolving every reference of a large
//! project (e.g. Django) through it overflows the arena's u32 handle space.
//!
//! References are resolved per *symbol*: the first query for a definition named `foo`
//! resolves every reference to `foo` in the project in one go and caches the results, so
//! each reference is stitched at most once per graph. Common symbols (`get`, `post`, ...)
//! have thousands of candidate references; those are split into batches that run on all
//! cores, sharing one deadline so a timeout still keeps everything found so far.
//!
//! Concurrency: the graph sits behind an `RwLock` (queries share it read-only, indexing
//! takes it exclusively) and the result cache behind a `Mutex` that is only held briefly.
//! Lock order is always graph state, then cache.

use std::collections::{HashMap, HashSet};
use std::fs;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Condvar, Mutex, MutexGuard, OnceLock, RwLock};
use std::thread;
use std::time::{Duration, Instant};

use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use stack_graphs::{
    arena::Handle,
    graph::{File, Node, StackGraph, Symbol},
    partial::PartialPaths,
    stitching::{ForwardPartialPathStitcher, GraphEdgeCandidates, StitcherConfig},
    CancelAfterDuration,
};
use tree_sitter_stack_graphs::{StackGraphLanguage, Variables};

const PYTHON_TSG: &str = include_str!("../custom_tsg/python.tsg");

/// References stitched together in one batch (one `PartialPaths` arena).
const BATCH_SIZE: usize = 64;

/// (relative file path, 0-based line, 0-based utf8 column)
type Location = (String, usize, usize);

struct GraphState {
    graph: StackGraph,
    language: StackGraphLanguage,
    indexed_files: HashSet<String>,
    /// Index of reference nodes by symbol, built on first query. Reset when a file is added.
    refs_by_symbol: OnceLock<HashMap<Handle<Symbol>, Vec<Handle<Node>>>>,
}

#[derive(Default)]
struct Cache {
    /// Symbols whose references are resolved into `refs_by_def`, with whether resolution
    /// completed (false: hit the deadline, results are partial).
    resolved: HashMap<Handle<Symbol>, bool>,
    /// Symbols some thread is resolving right now; others wait instead of duplicating work.
    in_progress: HashSet<Handle<Symbol>>,
    refs_by_def: HashMap<Handle<Node>, HashSet<Handle<Node>>>,
    def_by_ref: HashMap<Handle<Node>, Option<Handle<Node>>>,
}

impl GraphState {
    fn index_file(
        &mut self,
        absolute_path: &str,
        relative_path: &str,
        timeout: Duration,
    ) -> Result<bool, String> {
        if self.indexed_files.contains(relative_path) {
            return Ok(false);
        }
        let bytes = fs::read(absolute_path).map_err(|e| format!("{absolute_path}: {e}"))?;
        let source = String::from_utf8_lossy(&bytes);

        // Mark as indexed up front: a failed build may leave partial nodes in the graph,
        // and re-running it would add duplicates.
        self.indexed_files.insert(relative_path.to_string());
        self.refs_by_symbol = OnceLock::new();

        let file = self
            .graph
            .add_file(relative_path)
            .map_err(|_| format!("{relative_path}: file already in graph"))?;
        let globals = Variables::new();
        let cancel = tree_sitter_stack_graphs::CancelAfterDuration::new(timeout);
        self.language
            .build_stack_graph_into(&mut self.graph, file, &source, &globals, &cancel)
            .map_err(|e| format!("{relative_path}: {e}"))?;
        Ok(true)
    }

    fn refs_by_symbol(&self) -> &HashMap<Handle<Symbol>, Vec<Handle<Node>>> {
        self.refs_by_symbol.get_or_init(|| {
            let mut map: HashMap<Handle<Symbol>, Vec<Handle<Node>>> = HashMap::new();
            for node in self.graph.iter_nodes() {
                let n = &self.graph[node];
                if n.is_reference() {
                    if let Some(symbol) = n.symbol() {
                        map.entry(symbol).or_default().push(node);
                    }
                }
            }
            map
        })
    }

    fn nodes_at(
        &self,
        file: Handle<File>,
        line: usize,
        col: usize,
        want: fn(&Node) -> bool,
    ) -> Vec<Handle<Node>> {
        let mut exact = Vec::new();
        let mut containing = Vec::new();
        for node in self.graph.nodes_for_file(file) {
            if !want(&self.graph[node]) {
                continue;
            }
            let Some(info) = self.graph.source_info(node) else {
                continue;
            };
            let span = &info.span;
            if span.start.line != line {
                continue;
            }
            let start_col = span.start.column.utf8_offset;
            if start_col == col {
                exact.push(node);
            } else if start_col <= col && span.end.line == line && col < span.end.column.utf8_offset
            {
                containing.push(node);
            }
        }
        if exact.is_empty() {
            containing
        } else {
            exact
        }
    }

    fn location(&self, node: Handle<Node>) -> Option<Location> {
        let file = self.graph[node].file()?;
        let info = self.graph.source_info(node)?;
        Some((
            self.graph[file].name().to_string(),
            info.span.start.line,
            info.span.start.column.utf8_offset,
        ))
    }

    /// Stitch complete paths from `refs`, in batches spread over all cores.
    /// Returns (reference, definition, path length) triples and whether every batch finished
    /// before `deadline`.
    fn stitch(
        &self,
        refs: &[Handle<Node>],
        deadline: Instant,
    ) -> (Vec<(Handle<Node>, Handle<Node>, usize)>, bool) {
        let batches: Vec<&[Handle<Node>]> = refs.chunks(BATCH_SIZE).collect();
        let next = AtomicUsize::new(0);
        let timed_out = AtomicBool::new(false);

        let run_worker = || {
            let mut found = Vec::new();
            loop {
                let index = next.fetch_add(1, Ordering::Relaxed);
                let Some(batch) = batches.get(index) else {
                    break;
                };
                let remaining = deadline.saturating_duration_since(Instant::now());
                if remaining.is_zero() {
                    timed_out.store(true, Ordering::Relaxed);
                    break;
                }
                let mut partials = PartialPaths::new();
                let cancel = CancelAfterDuration::new(remaining);
                let result = ForwardPartialPathStitcher::find_all_complete_partial_paths(
                    &mut GraphEdgeCandidates::new(&self.graph, &mut partials, None),
                    batch.iter().copied(),
                    StitcherConfig::default(),
                    &cancel,
                    |_graph, _partials, path| {
                        found.push((path.start_node, path.end_node, path.edges.len()))
                    },
                );
                if result.is_err() {
                    timed_out.store(true, Ordering::Relaxed);
                }
            }
            found
        };

        let workers = thread::available_parallelism()
            .map_or(1, |n| n.get())
            .min(batches.len());
        let found = if workers <= 1 {
            run_worker()
        } else {
            thread::scope(|scope| {
                let handles: Vec<_> = (0..workers).map(|_| scope.spawn(run_worker)).collect();
                handles
                    .into_iter()
                    .flat_map(|h| h.join().unwrap_or_default())
                    .collect()
            })
        };
        (found, !timed_out.load(Ordering::Relaxed))
    }
}

/// Removes a symbol from `in_progress` and wakes waiters, even if resolution panics.
struct InProgressGuard<'a> {
    graph: &'a ProjectGraph,
    symbol: Handle<Symbol>,
}

impl Drop for InProgressGuard<'_> {
    fn drop(&mut self) {
        self.graph.cache().in_progress.remove(&self.symbol);
        self.graph.cache_changed.notify_all();
    }
}

/// A stack graph for one project. Safe to share across Python threads: calls release the
/// GIL, and queries run concurrently.
#[pyclass(frozen)]
struct ProjectGraph {
    state: RwLock<GraphState>,
    cache: Mutex<Cache>,
    cache_changed: Condvar,
}

impl ProjectGraph {
    fn cache(&self) -> MutexGuard<'_, Cache> {
        self.cache.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    /// Resolve every reference to `symbol` in the project. Returns false on timeout.
    fn resolve_symbol(&self, state: &GraphState, symbol: Handle<Symbol>, deadline: Instant) -> bool {
        {
            let mut cache = self.cache();
            loop {
                if let Some(&complete) = cache.resolved.get(&symbol) {
                    return complete;
                }
                if !cache.in_progress.contains(&symbol) {
                    cache.in_progress.insert(symbol);
                    break;
                }
                cache = self
                    .cache_changed
                    .wait(cache)
                    .unwrap_or_else(|poisoned| poisoned.into_inner());
            }
        }
        let _guard = InProgressGuard { graph: self, symbol };

        let refs = state
            .refs_by_symbol()
            .get(&symbol)
            .map(Vec::as_slice)
            .unwrap_or_default();
        let (found, complete) = state.stitch(refs, deadline);

        let mut cache = self.cache();
        for (reference, definition, _) in found {
            cache.refs_by_def.entry(definition).or_default().insert(reference);
        }
        cache.resolved.insert(symbol, complete);
        complete
    }

    fn query_references(
        &self,
        relative_path: &str,
        line: usize,
        col: usize,
        timeout: Duration,
    ) -> (Vec<Location>, bool) {
        let deadline = Instant::now() + timeout;
        let state = self.state.read().unwrap_or_else(|p| p.into_inner());
        let Some(file) = state.graph.get_file(relative_path) else {
            return (vec![], true);
        };
        let mut complete = true;
        let mut references = HashSet::new();
        for def in state.nodes_at(file, line, col, Node::is_definition) {
            let Some(symbol) = state.graph[def].symbol() else {
                continue;
            };
            complete &= self.resolve_symbol(&state, symbol, deadline);
            if let Some(refs) = self.cache().refs_by_def.get(&def) {
                references.extend(refs.iter().copied());
            }
        }
        let mut result: Vec<Location> = references
            .into_iter()
            .filter_map(|reference| state.location(reference))
            .collect();
        result.sort();
        result.dedup();
        (result, complete)
    }

    fn query_definition(
        &self,
        relative_path: &str,
        line: usize,
        col: usize,
        timeout: Duration,
    ) -> Option<Location> {
        let deadline = Instant::now() + timeout;
        let state = self.state.read().unwrap_or_else(|p| p.into_inner());
        let file = state.graph.get_file(relative_path)?;
        for reference in state.nodes_at(file, line, col, Node::is_reference) {
            let cached = self.cache().def_by_ref.get(&reference).copied();
            let definition = match cached {
                Some(definition) => definition,
                None => {
                    // Several complete paths can exist (e.g. one ending at an import binding
                    // and one at the imported definition). The longest one followed the chain
                    // furthest, i.e. reached the actual definition.
                    let (found, _) = state.stitch(&[reference], deadline);
                    let definition = found
                        .into_iter()
                        .max_by_key(|(_, _, len)| *len)
                        .map(|(_, definition, _)| definition);
                    self.cache().def_by_ref.insert(reference, definition);
                    definition
                }
            };
            if let Some(location) = definition.and_then(|d| state.location(d)) {
                return Some(location);
            }
        }
        None
    }
}

#[pymethods]
impl ProjectGraph {
    #[new]
    fn new(language: &str) -> PyResult<Self> {
        let (grammar, tsg): (tree_sitter::Language, &str) = match language {
            "py" => (tree_sitter_python::LANGUAGE.into(), PYTHON_TSG),
            _ => {
                return Err(PyValueError::new_err(format!(
                    "Language {language} is not supported"
                )))
            }
        };
        let language = StackGraphLanguage::from_str(grammar, tsg)
            .map_err(|e| PyRuntimeError::new_err(format!("Invalid TSG: {e}")))?;
        Ok(Self {
            state: RwLock::new(GraphState {
                graph: StackGraph::new(),
                language,
                indexed_files: HashSet::new(),
                refs_by_symbol: OnceLock::new(),
            }),
            cache: Mutex::new(Cache::default()),
            cache_changed: Condvar::new(),
        })
    }

    /// Add a file to the graph. Returns False if it was already indexed.
    /// Raises ValueError if the file could not be (fully) processed.
    #[pyo3(signature = (absolute_path, relative_path, timeout_secs=30.0))]
    fn index_file(
        &self,
        py: Python<'_>,
        absolute_path: &str,
        relative_path: &str,
        timeout_secs: f64,
    ) -> PyResult<bool> {
        py.allow_threads(|| {
            let mut state = self.state.write().unwrap_or_else(|p| p.into_inner());
            let result = state.index_file(
                absolute_path,
                relative_path,
                Duration::from_secs_f64(timeout_secs),
            );
            if matches!(result, Ok(true) | Err(_)) {
                // New nodes can change what any reference resolves to.
                *self.cache() = Cache::default();
            }
            result
        })
        .map_err(PyValueError::new_err)
    }

    /// References to the definition at (line, col), as ([(rel_path, line, col)], complete).
    /// `complete` is False if resolution was cut off by the timeout.
    #[pyo3(signature = (relative_path, line, col, timeout_secs=30.0))]
    fn find_references(
        &self,
        py: Python<'_>,
        relative_path: &str,
        line: usize,
        col: usize,
        timeout_secs: f64,
    ) -> (Vec<Location>, bool) {
        py.allow_threads(|| {
            self.query_references(relative_path, line, col, Duration::from_secs_f64(timeout_secs))
        })
    }

    /// Definition of the reference at (line, col), as (rel_path, line, col) or None.
    #[pyo3(signature = (relative_path, line, col, timeout_secs=5.0))]
    fn find_definition(
        &self,
        py: Python<'_>,
        relative_path: &str,
        line: usize,
        col: usize,
        timeout_secs: f64,
    ) -> Option<Location> {
        py.allow_threads(|| {
            self.query_definition(relative_path, line, col, Duration::from_secs_f64(timeout_secs))
        })
    }

    fn file_count(&self) -> usize {
        self.state
            .read()
            .unwrap_or_else(|p| p.into_inner())
            .indexed_files
            .len()
    }
}

#[pymodule]
fn stack_graph(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<ProjectGraph>()?;
    Ok(())
}
