use std::collections::HashMap;
use std::fs;

use pyo3::prelude::*;
use stack_graphs::{
    graph::{Node, StackGraph},
    partial::PartialPaths,
    stitching::{Database, DatabaseCandidates, ForwardPartialPathStitcher, StitcherConfig},
};
use tree_sitter_stack_graphs::{CancellationFlag, NoCancellation, StackGraphLanguage, Variables};

#[pyclass(unsendable)]
struct Parser {
    stack_graph: StackGraph,
    language: StackGraphLanguage,
    partials: PartialPaths,
    db: Database,
    reference_map: HashMap<(String, usize, String), Vec<(String, usize, String)>>,
    primed: bool,
}

#[pyfunction]
fn init_parser(language_str: &str) -> PyResult<Parser> {
    let stack_graph = StackGraph::new();
    let manifest_dir = env!("CARGO_MANIFEST_DIR");

    let (grammar, tsg_source) = match language_str {
        "py" => {
            let grammar: tree_sitter::Language = tree_sitter_python::LANGUAGE.into();
            let tsg_source_file =
                fs::read_to_string(format!("{}/custom_tsg/python.tsg", manifest_dir))
                    .expect("Error reading tsg file");
            let tsg_source = tsg_source_file.to_string();
            (grammar, tsg_source)
        },
        "js" => {
          let grammar: tree_sitter::Language = tree_sitter_javascript::LANGUAGE.into();
          let tsg_source = tree_sitter_stack_graphs_javascript::STACK_GRAPHS_TSG_SOURCE.to_string();
          (grammar, tsg_source)
        },
        "jsx" => {
          let grammar: tree_sitter::Language = tree_sitter_javascript::LANGUAGE.into();
          let tsg_source = tree_sitter_stack_graphs_javascript::STACK_GRAPHS_TSG_SOURCE.to_string();
          (grammar, tsg_source)
        },
        "ts" => {
          let grammar: tree_sitter::Language = tree_sitter_typescript::LANGUAGE_TYPESCRIPT.into();
          let tsg_source_file =
                fs::read_to_string(format!("{}/custom_tsg/typescript.tsg", manifest_dir))
                    .expect("Error reading tsg file");
          let tsg_source = tsg_source_file.to_string();
          (grammar, tsg_source)
        },
        "tsx" => {
          let grammar: tree_sitter::Language = tree_sitter_typescript::LANGUAGE_TSX.into();
          let tsg_source = tree_sitter_stack_graphs_typescript::STACK_GRAPHS_TSG_TSX_SOURCE.to_string();
          (grammar, tsg_source)
        },
        _ => return Err(PyErr::new::<pyo3::exceptions::PyValueError, _>(format!(
            "Language {} is not supported",
            language_str
        ))),
    };
    let parser = Parser {
      stack_graph: stack_graph,
      language: StackGraphLanguage::from_str(grammar, tsg_source.as_str())
          .expect("Error getting language"),
      partials: PartialPaths::new(),
      db: Database::new(),
      reference_map: HashMap::new(),
      primed: false,
    };
    Ok(parser)
}

#[pyfunction]
fn parse_file(parser: &mut Parser, absolute_file_path: &str, relative_file_path: &str) {
    let file_handle = parser.stack_graph.get_or_create_file(relative_file_path);
    let globals = Variables::new();
    let source_file = fs::read_to_string(absolute_file_path).expect("Error reading file");
    let source_code = source_file.as_str();
    parser
        .language
        .build_stack_graph_into(
            &mut parser.stack_graph,
            file_handle,
            source_code,
            &globals,
            &NoCancellation,
        )
        .expect(format!("Error building stack graph {}", absolute_file_path).as_str());

    let stitcher_config = StitcherConfig::default();
    ForwardPartialPathStitcher::find_minimal_partial_path_set_in_file(
        &parser.stack_graph,
        &mut parser.partials,
        file_handle,
        stitcher_config,
        &(&NoCancellation as &dyn CancellationFlag),
        |graph, arena, path| {
            parser.db.add_partial_path(graph, arena, path.clone());
        },
    )
    .expect("Stitch failed");
}

#[pyfunction]
fn prime_find_references(parser: &mut Parser) {
    if parser.primed {
        return;
    }
    let references = parser
        .stack_graph
        .iter_nodes()
        .filter(|handle| parser.stack_graph[*handle].is_reference());
    ForwardPartialPathStitcher::find_all_complete_partial_paths(
        &mut DatabaseCandidates::new(&parser.stack_graph, &mut parser.partials, &mut parser.db),
        references,
        StitcherConfig::default(),
        &(&NoCancellation as &dyn CancellationFlag),
        |graph, arena, path| {
            // This closure is called with each successfully stitched path,
            // i.e. each reference -> definition resolution path.
            // Where the start node is the reference and the definition is the end node
            let start: &Node = &graph[path.start_node];
            let start_source_info = graph
                .source_info(path.start_node)
                .expect("Could not get source info");
            let end = &graph[path.end_node];
            let end_source_info = graph
                .source_info(path.end_node)
                .expect("Could not get source info");
            let end_symbol = &graph[end.symbol().unwrap()];
            let end_file = &graph[end.file().unwrap()];

            let start_symbol = &graph[start.symbol().unwrap()];
            let start_file = &graph[start.file().unwrap()];

            let key = (
                end_symbol.to_string(),
                end_source_info.span.start.line,
                end_file.name().to_string(),
            );
            // let value = (start_symbol.to_string(), start_source_info.span.start.line, start_file.name().to_string());
            // Add the reference to the map
            let value = vec![(
                start_symbol.to_string(),
                start_source_info.span.start.line,
                start_file.name().to_string(),
            )];
            parser
                .reference_map
                .entry(key)
                .or_insert_with(Vec::new)
                .extend(value);
        },
    )
    .expect("No path");
    parser.primed = true;
}

#[pyfunction]
fn find_references(
    parser: &mut Parser,
    entity_name: &str,
    entity_start_line_idx: usize,
    file_path: &str,
) -> PyResult<Vec<(String, usize, String)>> {
    if !parser.primed {
      prime_find_references(parser);
    }
    if let Some(references) = parser.reference_map.get(&(
        entity_name.to_string(),
        entity_start_line_idx,
        file_path.to_string(),
    )) {
        return Ok(references.clone());
    }

    return Ok(vec![]);
}

#[pyfunction]
fn dump_references(parser: &Parser) -> PyResult<()> {
    for (key, value) in &parser.reference_map {
        println!("Key: {:?}, Value: {:?}", key, value);
    }
    Ok(())
}

#[pymodule]
fn stack_graph(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(init_parser, m)?)?;
    m.add_function(wrap_pyfunction!(parse_file, m)?)?;
    m.add_function(wrap_pyfunction!(prime_find_references, m)?)?;
    m.add_function(wrap_pyfunction!(find_references, m)?)?;
    m.add_function(wrap_pyfunction!(dump_references, m)?)?;
    Ok(())
}
