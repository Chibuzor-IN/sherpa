import asyncio
from typing import List, Optional, Tuple

import tree_sitter_python as tspython

from tree_sitter import Language, Parser

from indexer.llm import LLM
from indexer.utils import asyncify_iter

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
        
    def __init__(self, file_path):
        # TODO: Separate parsing from summarisation
        data = None
        with open(file_path, "r") as file:
            data = file.read()

        data = data.encode("utf-8")
        self.tree = parser.parse(data)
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

    def get_parameters_for_function(self, start_line: int, end_line: int) -> List[str]:
        function_definition = self.get_lines(start_line, end_line)
        function_tree = parser.parse(function_definition.encode("utf-8"))
        function_captures = PythonParser.function_query.matches(function_tree.root_node)
        function_dicts = [capture[1] for capture in function_captures]

        # We only want to get the parameters for the top level function definition
        function_data = function_dicts[0]
        param_captures = PythonParser.function_param_query.matches(function_data["function.parameters"][0])
        param_dicts = [capture[1] for capture in param_captures]
        params = {}
        for param in param_dicts:
            if not "param.type" in param:
                continue
            
            param_name = param["param.name"][0].text.decode("utf-8")
            param_type = param["param.type"][0].text.decode("utf-8")
            params[param_name] = param_type
        
        return params
            
    def get_base_classes(self, start_line: int, end_line: int) -> List[str]:
        # Get the class_definition node from the start_line and end_line
        # And parse the class_definition node to get the base classes
        class_definition_bytes = self.file_lines[start_line - 1 : end_line + 1]
        class_definition = "\n".join(
            [line.decode("utf-8") for line in class_definition_bytes]
        )
        class_tree = parser.parse(class_definition.encode("utf-8"))
        captures = PythonParser.class_query.matches(class_tree.root_node)
        class_dicts = [capture[1] for capture in captures]
        base_classes = []

        for class_data in class_dicts:
            if "class.bases" in class_data:
                base_classes = [
                    node.text.decode("utf-8")
                    for node in class_data["class.bases"][0].children
                    if node.type == "identifier"
                ]

        return base_classes

    def get_imports(self):
        captures = PythonParser.import_query.matches(self.tree.root_node)
        import_dicts = [capture[1] for capture in captures]
        parsed_imports = {}
        # We want to return a map of imported_name -> (module_path, actual_name)
        for import_dict in import_dicts:
            module_path = None
            if "module.relative_path" in import_dict:
                module_path = import_dict["module.relative_path"][0].text.decode("utf-8")
            elif "module.path" in import_dict:
                module_path = import_dict["module.path"][0].text.decode("utf-8")
            elif "alias.actual_name" in import_dict:
                module_path = import_dict["alias.actual_name"][0].text.decode("utf-8")

            assert module_path is not None
            if "module.imported_name" in import_dict:
                imported_name = import_dict["module.imported_name"][0].text.decode("utf-8")
                parsed_imports[imported_name] = (module_path, None)
            elif "module.aliased_import" in import_dict:
                actual_name = import_dict["alias.actual_name"][0].text.decode("utf-8")
                aliased_name = import_dict["alias.aliased_name"][0].text.decode("utf-8")
                parsed_imports[aliased_name] = (module_path, actual_name)
        
        return parsed_imports

    def resolve_import_origin(self, reference_name: str) -> Optional[Tuple[str, str]]:
        # We want to find the file path of the module that defines the reference_name
        # We will do this by searching for the import statement that imports the reference_name
        # Then we check if the reference is a plain one or an alias
        # We then return the file path of the module that defines the reference_name
        import_map = self.get_imports()
        if reference_name in import_map:
            module_path, actual_name = import_map[reference_name]
            return (module_path, actual_name or reference_name)
        else:
            return None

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

    def get_top_level_variables(self):
        pass

    def get_code_blocks(self):
        pass
