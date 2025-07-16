import os

import tree_sitter_javascript as tsjavascript
import tree_sitter_typescript as tstypescript

from tree_sitter import Language, Parser, Node as TreeSitterNode

from indexer.constants import ReferenceTypeChoices
from indexer.parser.base import TreeSitterParser

from typing import Any, Dict, List

from indexer.reference_finder import ReferenceFinder

JS_LANGUAGE = Language(tsjavascript.language())
TS_LANGUAGE = Language(tstypescript.language_typescript())
TSX_LANGUAGE = Language(tstypescript.language_tsx())


class BaseJavascriptParser(TreeSitterParser):
    class_query_str = """
        (
          (class_declaration
            name: (identifier) @class.name
            (class_heritage
              (identifier)? @class.bases)? 
            body: (class_body) @class.body
          )
        )
    """

    function_query_str = """
        [
          ;; Function Declarations
          (function_declaration
            name: (identifier) @function.name
            parameters: (formal_parameters) @function.parameters
            body: (statement_block) @function.body)

          ;; Function Expressions (e.g., const foo = function(...) { ... })
          (lexical_declaration
            (variable_declarator
              name: (identifier) @function.name
              value: [
                (function_expression
                  parameters: (formal_parameters) @function.parameters
                  body: (statement_block) @function.body)
                (object 
                  (method_definition
                    name: (property_identifier) @function.name
                    parameters: (formal_parameters) @function.parameters
                    body: (statement_block) @function.body))
                ]
            ))

          ;; Arrow Functions (e.g., const foo = (args) => { ... })
          (lexical_declaration
            (variable_declarator
              name: (identifier) @function.name
              value: (arrow_function
                parameters: (formal_parameters) @function.parameters
                body: (statement_block) @function.body)))
          
          ;; Method Definitions in Objects
          (pair
            key: (property_identifier) @function.name
            value: (arrow_function
              parameters: (formal_parameters) @function.parameters
              body: (statement_block) @function.body))
          (pair
            key: (property_identifier) @function.name
            value: (function_expression
              parameters: (formal_parameters) @function.parameters
              body: (statement_block) @function.body))
        ]
    """

    top_level_variable_query_str = """
        [(program
          (variable_declaration
            (variable_declarator
              name: (identifier) @variable.name
              value: (_) @variable.value)))

        (program
          (lexical_declaration
            (variable_declarator
              name: (identifier) @variable.name
              value: (_) @variable.value)))

        (program
          (export_statement
            declaration: (lexical_declaration
              (variable_declarator
                name: (identifier) @variable.name
                value: (_) @variable.value))))
        ]
    """

    identifier_query_str = """
      (identifier) @identifier.name
    """

    class_query = JS_LANGUAGE.query(class_query_str)

    function_query = JS_LANGUAGE.query(function_query_str)

    top_level_variable_query = JS_LANGUAGE.query(top_level_variable_query_str)

    identifier_query = JS_LANGUAGE.query(identifier_query_str)

    async def find_references(
        self,
        reference_finder: ReferenceFinder,
        entity_name: str,
        entity_type: str,
        definition_start_line_idx: int,
        definition_start_col_idx: int,
        definition_rel_path: str,
        project_base_path: str,
    ) -> List[Dict[str, Any]]:
        # Extract all references to the entity within the file
        # This method is expected to work for both JavaScript and TypeScript
        definition_full_path = os.path.join(project_base_path, definition_rel_path)
        references = await reference_finder.find_references(
            definition_full_path, definition_start_line_idx, definition_start_col_idx
        )
        data = []
        parsers: Dict[str, TreeSitterParser] = {}

        for reference in references:
            (line_idx, reference_full_path) = reference
            reference_rel_path = os.path.relpath(reference_full_path, project_base_path)

            ParserClass = self.__class__
            parser = parsers.get(reference_full_path, ParserClass(reference_full_path))
            parsers[reference_full_path] = parser

            node = TreeSitterParser.find_node_by_position_and_text(
                parser.tree.root_node, line_idx, entity_name, parser.source_code
            )
            if not node:
                continue

            # Finding entities that are defined above the reference
            reference_type = None
            definition_line_number = None
            while node:
                # Non-terminal nodes to determine the reference type
                # JavaScript-specific node types
                match node.type:
                    case (
                        "property_identifier"
                        | "identifier"
                        | "new_expression"
                        | "type_identifier"
                    ):
                        reference_type = ReferenceTypeChoices.DIRECT_REFERENCE
                    case "call_expression":
                        # This can be a function call or a class instantiation
                        reference_type = (
                            ReferenceTypeChoices.FUNCTION_CALL
                            if entity_type == "function"
                            else ReferenceTypeChoices.DIRECT_REFERENCE
                        )
                    case "extends_clause":
                        if entity_type == "class":
                            reference_type = ReferenceTypeChoices.CLASS_INHERITANCE
                    case "extends_type_clause":
                        if entity_type == "interface":
                            reference_type = ReferenceTypeChoices.TYPE_EXTENSION

                terminal_node_types = {
                    "class_declaration",
                    "function_declaration",
                    "method_definition",
                    "arrow_function",
                    "function_expression",
                    "interface_declaration",
                    "pair",
                }
                unnamed_terminal_node_types = {"arrow_function", "function_expression"}
                name_node_types = {
                    "property_identifier",
                    "identifier",
                    "type_identifier",
                }
                # Terminal nodes to determine the definition line number
                # JavaScript-specific definition patterns
                if node.type in unnamed_terminal_node_types:
                    # In this case, we want to find the named sibling node
                    siblings: List[TreeSitterNode] = node.parent.children
                    name_node = next(
                        (
                            sibling
                            for sibling in siblings
                            if sibling.type in name_node_types
                        ),
                        None,
                    )
                    if not name_node:
                        node = node.parent
                        continue

                    definition_line_number = name_node.start_point[0] + 1
                    reference_type = (
                        reference_type or ReferenceTypeChoices.DIRECT_REFERENCE
                    )
                elif node.type in terminal_node_types:
                    definition_line_number = node.start_point[0] + 1
                    reference_type = (
                        reference_type or ReferenceTypeChoices.DIRECT_REFERENCE
                    )
                    break

                node = node.parent

            if reference_type and definition_line_number:
                data.append(
                    {
                        "reference_type": reference_type,
                        "definition_line_number": definition_line_number,
                        "definition_rel_path": reference_rel_path,
                    }
                )

        return data


class BaseTypescriptParser(BaseJavascriptParser):
    class_query_str = """
        (
          (class_declaration
            name: (type_identifier) @class.name
            (class_heritage
              (_) @class.bases)?
            body: (class_body) @class.body)
        )
    """

    function_query_str = """
        [
          ;; Function Declarations
          (function_declaration
            name: (identifier) @function.name
            parameters: (formal_parameters) @function.parameters
            body: (statement_block) @function.body)

          ;; Function Expressions
          (lexical_declaration
            (variable_declarator
              name: (identifier) @function.name
              value: [
                (function_expression
                  parameters: (formal_parameters) @function.parameters
                  body: (statement_block) @function.body)
                (object
                  (method_definition
                    name: (_) @function.name
                    parameters: (formal_parameters) @function.parameters
                    body: (statement_block) @function.body))
              ]))

          ;; Arrow Functions
          (lexical_declaration
            (variable_declarator
              name: (identifier) @function.name
              value: (arrow_function
                parameters: (formal_parameters) @function.parameters
                body: (statement_block) @function.body)))
          
          ;; Method Definitions in Objects
          (pair
            key: (property_identifier) @function.name
            value: (arrow_function
              parameters: (formal_parameters) @function.parameters
              body: (statement_block) @function.body))
          (pair
            key: (property_identifier) @function.name
            value: (function_expression
              parameters: (formal_parameters) @function.parameters
              body: (statement_block) @function.body))
        ]
    """

    top_level_variable_query_str = """
        [(program
          (variable_declaration
            (variable_declarator
              name: (identifier) @variable.name
              value: (_) @variable.value)))

        (program
          (lexical_declaration
            (variable_declarator
              name: (identifier) @variable.name
              value: (_) @variable.value)))

        (program
          (export_statement
            declaration: (lexical_declaration
              (variable_declarator
                name: (identifier) @variable.name
                value: (_) @variable.value))))
        ]
    """

    interface_query_str = """
        (interface_declaration
          name: (type_identifier) @interface.name
          body: (interface_body) @interface.body)
    """

    identifier_query_str = """
      (identifier) @identifier.name
    """


class JavascriptParser(BaseJavascriptParser):
    parser = Parser(JS_LANGUAGE)


class TypescriptParser(BaseTypescriptParser):
    parser = Parser(TS_LANGUAGE)

    class_query = TS_LANGUAGE.query(BaseTypescriptParser.class_query_str)
    function_query = TS_LANGUAGE.query(BaseTypescriptParser.function_query_str)
    top_level_variable_query = TS_LANGUAGE.query(
        BaseTypescriptParser.top_level_variable_query_str
    )
    interface_query = TS_LANGUAGE.query(BaseTypescriptParser.interface_query_str)
    identifier_query = TS_LANGUAGE.query(BaseTypescriptParser.identifier_query_str)


class JSXParser(JavascriptParser):
    pass


class TSXParser(TypescriptParser):
    parser = Parser(TSX_LANGUAGE)
    class_query = TSX_LANGUAGE.query(BaseTypescriptParser.class_query_str)
    function_query = TSX_LANGUAGE.query(BaseTypescriptParser.function_query_str)
    top_level_variable_query = TSX_LANGUAGE.query(
        BaseTypescriptParser.top_level_variable_query_str
    )
    interface_query = TSX_LANGUAGE.query(BaseTypescriptParser.interface_query_str)
    identifier_query = TSX_LANGUAGE.query(BaseTypescriptParser.identifier_query_str)
