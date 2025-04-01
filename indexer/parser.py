import asyncio
import os
import stack_graph

from typing import Any, Dict, List

from indexer.constants import ReferenceTypeChoices
import tree_sitter_python as tspython

from tree_sitter import Language, Parser

from indexer.llm import LLM

PY_LANGUAGE = Language(tspython.language())
parser = Parser(PY_LANGUAGE)

class PythonParser:
    class_query = PY_LANGUAGE.query(
        """
        (
          (class_definition
            name: (identifier) @class.name
            superclasses: (argument_list)? @class.bases
            body: (block) @class.body
          )
        )
    """
    )

    function_query = PY_LANGUAGE.query(
        """
      (
        (function_definition
          name: (identifier) @function.name
          parameters: (parameters) @function.parameters
          body: (block) @function.body
        )
      )
    """
    )

    function_param_query = PY_LANGUAGE.query("""
      ; Match untyped parameters
      (
        (parameters
          (identifier) @param.name
        )
      )

      ; Match typed parameters
      (
        (parameters
          (typed_parameter
            (identifier) @param.name
            type: (type [
              (string (string_content) @param.type)
              (identifier) @param.type
            ])
          )
        )
      )

      ; Match parameters with default values
      (
        (parameters
          (default_parameter
            (identifier) @param.name
            "=" (_) @param.default
          )
        )
      )

      ; Match typed parameters with default values
      (
        (parameters
          (typed_default_parameter
            (identifier) @param.name
            type: (type [
              (string (string_content) @param.type)
              (identifier) @param.type
            ])
            "=" (_) @param.default
          )
        )
      )
    """)

    # Looks like we can't match multiple alternate patterns with '+'
    # in a single query, so imports like from x import y, z
    # will be matched as separate import statements which is fine
    # https://github.com/tree-sitter/tree-sitter/discussions/3144
    import_query = PY_LANGUAGE.query(
      """
      [
        (
          import_from_statement 
            [
              module_name: (dotted_name) @module.path
              module_name: (
                            relative_import 
                              (import_prefix) @module.relative_prefix
                              (dotted_name) @module.path
                          ) @module.relative_path
            ]
            [
              name: (dotted_name) @module.imported_name
              name: (
                    aliased_import 
                      name: (dotted_name) @alias.actual_name
                      alias: (identifier) @alias.aliased_name
                  ) @module.aliased_import
            ]
        ) @from.import
        (
          import_statement
            [
              name: (dotted_name) @module.path
              name: (
                      aliased_import 
                        name: (dotted_name) @alias.actual_name
                        alias: (identifier) @alias.aliased_name
                    ) @module.aliased_import
            ]
        ) @plain.import
      ]
      """
    )

    instance_variable_query = PY_LANGUAGE.query("""
      (
        (assignment
          left: (attribute
            object: (identifier) @object.name
            attribute: (identifier) @variable.name
          )
          right: (_)
        ) @assignment
      )
    """)

    method_call_query = PY_LANGUAGE.query(
    """
    (
        call
            function: (attribute
                object: (identifier) @object.name
                attribute: (identifier) @method.name)
    )
    """)

    function_call_query = PY_LANGUAGE.query(
    """
    (
        (call
            function: (identifier) @function.name
        )
    )
    """)
 
    def __init__(self, file_path):
        # TODO: Separate parsing from summarisation
        data = None
        with open(file_path, "r") as file:
            data = file.read()

        data = data.encode("utf-8")
        self.tree = parser.parse(data)
        self.source_code = data
        self.file_lines = data.split(b"\n")
    
    def get_lines(self, start_line: int, end_line: int) -> str:
        line_bytes = self.file_lines[start_line - 1 : end_line + 1]
        lines = "\n".join(
            [line.decode("utf-8") for line in line_bytes]
        )

        return lines
        
    async def get_classes(self):
        # TODO: Collapse get_classes and get_functions into a single method
        captures = PythonParser.class_query.matches(self.tree.root_node)
        class_dicts = [capture[1] for capture in captures]
        
        async def process_class_data(class_data):
            name = class_data["class.name"][0].text.decode("utf-8")
            start_line = class_data["class.name"][0].start_point[0] + 1
            end_line = class_data["class.body"][0].end_point[0] + 1
            class_body = "\n".join(
                [
                    line.decode("utf-8")
                    for line in self.file_lines[start_line - 1 : end_line + 1]
                ]
            )
            return {
                    "name": name,
                    "start_line": start_line,
                    "end_line": end_line,
                    "definition": class_body,
                    "full_description": await LLM.summarise_entity(name, "class", class_body),
                }
        
        tasks = map(process_class_data, class_dicts)
        parsed_classes = await asyncio.gather(*tasks)
    
        return parsed_classes

    async def get_functions(self):
        captures = PythonParser.function_query.matches(self.tree.root_node)
        function_dicts = [capture[1] for capture in captures]

        async def process_function_data(func_data):
            name = func_data["function.name"][0].text.decode("utf-8")
            start_line = func_data["function.name"][0].start_point[0] + 1
            end_line = func_data["function.body"][0].end_point[0] + 1
            self.tree
            function_body = "\n".join(
                [
                    line.decode("utf-8")
                    for line in self.file_lines[start_line - 1 : end_line + 1]
                ]
            )
            return {
                    "name": name,
                    "start_line": start_line,
                    "end_line": end_line,
                    "definition": function_body,
                    "full_description": await LLM.summarise_entity(name, "function", function_body),
                }
        
        tasks = map(process_function_data, function_dicts)
        parsed_functions = await asyncio.gather(*tasks)

        return parsed_functions
    
    def get_class_variables(self, start_line: int, end_line: int) -> List[str]:
        class_definition_bytes = self.file_lines[start_line - 1 : end_line + 1]
        class_definition = "\n".join(
            [line.decode("utf-8") for line in class_definition_bytes]
        )
        class_tree = parser.parse(class_definition.encode("utf-8"))

        class_variables = set()
        instance_variable_captures = PythonParser.instance_variable_query.matches(class_tree.root_node)
        instance_variable_dicts = [capture[1] for capture in instance_variable_captures]
        for instance_variable_data in instance_variable_dicts:
            object_name = instance_variable_data["object.name"][0].text.decode("utf-8")
            variable_name = instance_variable_data["variable.name"][0].text.decode("utf-8")

            if object_name != 'self':
                continue
            
            class_variables.add(variable_name)
        
        return list(class_variables)

    @classmethod
    def find_node_by_position_and_text(cls, node, target_row: int, target_text: str, source_bytes: bytes):
        """
        Recursively search the AST for a node starting at the given row whose text matches target_text.
        """
        if node.start_point[0] == target_row:
            node_text = source_bytes[node.start_byte:node.end_byte].decode("utf8")
            if node_text == target_text:
                return node
        for child in node.children:
            result = cls.find_node_by_position_and_text(child, target_row, target_text, source_bytes)
            if result is not None:
                return result
        return None

    def find_references(self, stack_graph_parser: Any, entity_name: str, entity_type: str, definition_start_line_idx: int, definition_rel_path: str, project_base_path: str) -> List[Dict[str, Any]]:
        # Here we will extract all references to the entity within the file
        # And return the reference type and the line number of the definition of the referring entity
        references = stack_graph.find_references(stack_graph_parser, entity_name, definition_start_line_idx, definition_rel_path)
        data = []
        parsers: Dict[str, PythonParser] = {}
        for reference in references:
            (name, line_idx, reference_rel_path) = reference
            if name == 'self':
                # We want to skip references via the self keyword
                # as we'd cover those relationships explicitly
                continue
            
            reference_full_path = os.path.join(project_base_path, reference_rel_path)
            parser = parsers.get(reference_full_path, PythonParser(reference_full_path))
            parsers[reference_full_path] = parser

            node = PythonParser.find_node_by_position_and_text(parser.tree.root_node, line_idx, name, parser.source_code)
            if not node:
                continue
            
            # Finding entities that are defined above the reference
            reference_type = None
            definition_line_number = None
            while node:
                # Non-terminal nodes to determine the reference type
                # We break on some of the non-terminal nodes as their 
                # children are the terminal nodes that contain the actual
                # referring entity
                match node.type:
                    case "attribute" | "identifier":
                        reference_type = ReferenceTypeChoices.DIRECT_REFERENCE
                    case "call":
                        # This can be a function call or a class instantiation
                        reference_type = ReferenceTypeChoices.FUNCTION_CALL if entity_type == "function" else ReferenceTypeChoices.DIRECT_REFERENCE
                    case "argument_list":
                        if entity_type == "class" and node.parent and node.parent.type == "class_definition":
                            reference_type = ReferenceTypeChoices.CLASS_INHERITANCE
                    case "decorator":
                        reference_type = ReferenceTypeChoices.DECORATOR
                        break
                
                # Terminal nodes to determine the definition line number
                if node.type == "class_definition" or node.type == "function_definition":
                    definition_line_number = node.start_point[0] + 1
                    break

                node = node.parent
            
            # TODO: Find entities that are defined right below the reference
            # like decorators.
            if reference_type == ReferenceTypeChoices.DECORATOR:
                decorated_definition = node.parent
                definition_node = decorated_definition.child_by_field_name("definition")
                if definition_node:
                    definition_line_number = definition_node.start_point[0] + 1
            
            if reference_type and definition_line_number:
                data.append({
                    "reference_type": reference_type,
                    "definition_line_number": definition_line_number,
                    "definition_rel_path": reference_rel_path,
                })
                
        return data
