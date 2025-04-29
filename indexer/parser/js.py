import os 

import tree_sitter_javascript as tsjavascript
import tree_sitter_typescript as tstypescript

import stack_graph

from tree_sitter import Language, Parser

from indexer.constants import ReferenceTypeChoices
from indexer.parser.base import TreeSitterParser

from typing import Any, Dict, List

JS_LANGUAGE = Language(tsjavascript.language())
TS_LANGUAGE = Language(tstypescript.language_typescript())
TSX_LANGUAGE = Language(tstypescript.language_tsx())

class BaseJavascriptParser(TreeSitterParser):
    def find_references(self, stack_graph_parser: Any, entity_name: str, entity_type: str, definition_start_line_idx: int, definition_rel_path: str, project_base_path: str) -> List[Dict[str, Any]]:
        # Extract all references to the entity within the file
        references = stack_graph.find_references(stack_graph_parser, entity_name, definition_start_line_idx, definition_rel_path)
        data = []
        parsers: Dict[str, TreeSitterParser] = {}
        
        for reference in references:
            (name, line_idx, reference_rel_path) = reference
            if name == 'this':
                # Skip references via the 'this' keyword as we'd cover those relationships explicitly
                continue
            
            reference_full_path = os.path.join(project_base_path, reference_rel_path)
            ParserClass = self.__class__
            parser = parsers.get(reference_full_path, ParserClass(reference_full_path))
            parsers[reference_full_path] = parser

            node = TreeSitterParser.find_node_by_position_and_text(parser.tree.root_node, line_idx, name, parser.source_code)
            if not node:
                continue
            
            # Finding entities that are defined above the reference
            reference_type = None
            definition_line_number = None
            while node:
                # Non-terminal nodes to determine the reference type
                # JavaScript-specific node types
                match node.type:
                    case "property_identifier" | "identifier" | "new_expression" | "type_identifier":
                        reference_type = ReferenceTypeChoices.DIRECT_REFERENCE
                    case "call_expression":
                        # This can be a function call or a class instantiation
                        reference_type = ReferenceTypeChoices.FUNCTION_CALL if entity_type == "function" else ReferenceTypeChoices.DIRECT_REFERENCE
                    case "extends_clause":
                        if entity_type == "class":
                            reference_type = ReferenceTypeChoices.CLASS_INHERITANCE
                
                # Terminal nodes to determine the definition line number
                # JavaScript-specific definition patterns
                if node.type in ["class_declaration", "function_declaration", "method_definition", 
                                "arrow_function", "function_expression", "lexical_declaration"]:
                    definition_line_number = node.start_point[0] + 1
                    break

                node = node.parent
            
            if reference_type and definition_line_number:
                data.append({
                    "reference_type": reference_type,
                    "definition_line_number": definition_line_number,
                    "definition_rel_path": reference_rel_path,
                })
        
        return data
class JavascriptParser(BaseJavascriptParser):
    class_query = JS_LANGUAGE.query(
        """
        (
          (class_declaration
            name: (identifier) @class.name
            (class_heritage
              (identifier)? @class.bases)? 
            body: (class_body) @class.body
          )
        )
        """
    )

    function_query = JS_LANGUAGE.query(
        """[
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
        ]
        """
    )

    parser = Parser(JS_LANGUAGE)

class TypescriptParser(BaseJavascriptParser):
    # Note: look into if this will work for a .ts file 
    # that doesn't actually have types and is just plain js
    # if not, we can just merge the two parsers and do an
    # or on the class and function queries
    class_query = TS_LANGUAGE.query(
        """
        (
          (class_declaration
            name: (type_identifier) @class.name
            (class_heritage
               (extends_clause
                  value: (identifier)? @class.bases
               )
            )? 
            body: (class_body) @class.body
          )
        )
        """
    )

    function_query = TS_LANGUAGE.query(
        """
        (
          (function_declaration
            name: (identifier) @function.name
            parameters: (formal_parameters) @function.parameters
            body: (statement_block) @function.body
          )
        )
        """
    )
    parser = Parser(TS_LANGUAGE)

class JSXParser(JavascriptParser):
  pass

class TSXParser(TypescriptParser):
    parser = Parser(TSX_LANGUAGE)