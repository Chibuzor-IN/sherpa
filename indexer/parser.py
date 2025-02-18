import asyncio
from typing import Dict, List, Optional, Tuple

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

    def get_base_classes(self, start_line: int, end_line: int) -> List[Tuple[str, int]]:
        class_definition = self.get_lines(start_line, end_line)
        class_tree = parser.parse(class_definition.encode("utf-8"))
        captures = PythonParser.class_query.matches(class_tree.root_node)
        base_classes = []

        for class_data in [capture[1] for capture in captures]:
            if "class.bases" in class_data:
                base_classes.extend([
                    (node.text.decode("utf-8"), class_data["class.name"][0].start_point[0] + 1)
                    for node in class_data["class.bases"][0].children
                    if node.type == "identifier"
                ])

        return base_classes
    
    def get_composition_relationships(self, start_line: int, end_line: int) -> List[Tuple[str, int]]:
        class_definition = self.get_lines(start_line, end_line)
        class_tree = parser.parse(class_definition.encode("utf-8"))
        captures = PythonParser.instance_variable_query.matches(class_tree.root_node)
        compositions = []

        for var_data in [capture[1] for capture in captures]:
            object_name = var_data["object.name"][0].text.decode("utf-8")
            variable_name = var_data["variable.name"][0].text.decode("utf-8")
            if object_name == 'self':
                compositions.append((variable_name, var_data["object.name"][0].start_point[0] + 1))

        return compositions

    def get_metaclass_references(self, start_line: int, end_line: int) -> List[Tuple[str, int]]:
        class_definition = self.get_lines(start_line, end_line)
        class_tree = parser.parse(class_definition.encode("utf-8"))
        captures = PythonParser.class_query.matches(class_tree.root_node)
        metaclasses = []

        for class_data in [capture[1] for capture in captures]:
            if "class.bases" in class_data:
                for node in class_data["class.bases"][0].children:
                    metaclass_name = node.text.decode("utf-8")
                    if "Meta" in metaclass_name: 
                        metaclasses.append((metaclass_name, class_data["class.name"][0].start_point[0] + 1))

        return metaclasses

    def get_parameters_for_function(self, start_line: int, end_line: int) -> List[str]:
        function_definition = self.get_lines(start_line, end_line)
        function_tree = parser.parse(function_definition.encode("utf-8"))
        function_captures = PythonParser.function_query.matches(function_tree.root_node)
        function_dicts = [capture[1] for capture in function_captures]

        if not function_dicts:
            return []

        # We only want to get the parameters for the top level function definition
        function_data = function_dicts[0]
        param_captures = PythonParser.function_param_query.matches(function_data["function.parameters"][0])
        param_dicts = [capture[1] for capture in param_captures]
        type_references = []
        for param in param_dicts:
            if not "param.type" in param:
                continue

            param_type = param["param.type"][0].text.decode("utf-8")
            param_line = param["param.name"][0].start_point[0] + 1
            type_references.append((param_type, param_line))
        
        return type_references

    def get_class_attribute_references(self, start_line: int, end_line: int) -> List[Tuple[str, int]]:
        snippet = self.get_lines(start_line, end_line)
        class_tree = parser.parse(snippet.encode("utf-8"))
        captures = PythonParser.instance_variable_query.matches(class_tree.root_node)
        attributes = []

        for attr_data in [capture[1] for capture in captures]:
            referenced_class = attr_data["variable.name"][0].text.decode("utf-8")
            attr_line = attr_data["object.name"][0].start_point[0] + 1
            attributes.append((referenced_class, attr_line))

        return attributes

    def get_static_method_calls(self, start_line: int, end_line: int) -> List[Tuple[str, str, int]]:
        """
        Extracts static and class method calls within the specified lines.

        Returns:
            List[Tuple[str, str, int]]:
                - (class_name, method_name, line_number)
        """
        snippet = self.get_lines(start_line, end_line)
        snippet_tree = parser.parse(snippet.encode("utf-8"))
        captures = PythonParser.method_call_query.matches(snippet_tree.root_node)
        static_calls = []

        for call_data in [capture[1] for capture in captures]:
            class_name = call_data["object.name"][0].text.decode("utf-8")  # The class making the call
            method_name = call_data["method.name"][0].text.decode("utf-8")  # The static method being called
            call_line = call_data["object.name"][0].start_point[0] + 1  # The line number of the call

            # ✅ Step 1: Ensure it's a static/class method call (not an instance call)
            if class_name[0].isupper():
                static_calls.append((class_name, method_name, call_line))

        return static_calls

    def get_regular_function_calls(self, start_line: int, end_line: int, skip_local_scope_functions: bool=False) -> List[Tuple[str, int]]:
        """
        Extracts calls to regular (non-static) functions within the specified lines.

        Returns:
            List[Tuple[str, int]]:
                - (function_name, line_number)
        """
        snippet = self.get_lines(start_line, end_line)
        function_tree = parser.parse(snippet.encode("utf-8"))
        captures = PythonParser.function_call_query.matches(function_tree.root_node)
        function_calls = []
        # We want to be able to skip function calls that are defined within the same entity
        function_definitions = {
            capture[1]["function.name"][0].text.decode("utf-8")
            for capture in PythonParser.function_query.matches(function_tree.root_node)
        } if skip_local_scope_functions else {}

        for call_data in [capture[1] for capture in captures]:
            function_name = call_data["function.name"][0].text.decode("utf-8")
            call_line = call_data["function.name"][0].start_point[0] + 1
            if skip_local_scope_functions and function_name in function_definitions:
                continue
            
            function_calls.append((function_name, call_line))

        return function_calls
    
    def get_decorator_references(self, start_line: int, end_line: int) -> List[Tuple[str, int]]:
        """
        Extracts decorator references within the specified lines.

        Returns:
            List[Tuple[str, int]]:
                - (decorator_name, line_number)
        """
        snippet = self.get_lines(start_line, end_line)
        function_tree = parser.parse(snippet.encode("utf-8"))
        captures = PythonParser.decorator_query.matches(function_tree.root_node)
        decorator_references = []

        for decorator_data in [capture[1] for capture in captures]:
            decorator_name = decorator_data["decorator.name"][0].text.decode("utf-8")
            decorator_line = decorator_data["decorator.name"][0].start_point[0] + 1
            decorator_references.append((decorator_name, decorator_line))

        return decorator_references
    
    def extract_dependencies(self, start_line: int, end_line: int, exclude_lines: set) -> List[Dict[str, str]]:
        """
        Extracts all outbound dependencies within the specified start and end lines,
        while ignoring already-processed nested entities to prevent duplicate references.

        Args:
            start_line (int): The starting line of the entity.
            end_line (int): The ending line of the entity.
            exclude_lines (set[int]): A set of line numbers already processed by nested entities.

        Returns:
            list[dict]: A list of structured references, each containing:
                - reference_type: The type of dependency.
                - referenced_entity: The entity being referenced.
                - referenced_type: The type of the referenced entity.
        """
        dependencies = []

        def is_excluded(line):
            """Returns True if a line should be skipped (belongs to a nested entity)."""
            return line in exclude_lines

        def process_reference(reference_type, entity_name, line, parent_entity=None):
            if not is_excluded(line):
                reference = {
                    "reference_type": reference_type,
                    "referenced_entity": entity_name,
                }
                if reference_type == ReferenceTypeChoices.STATIC_METHOD_CALL and parent_entity:
                    reference["parent_entity"] = parent_entity
                return reference

        dependencies.extend(filter(None, map(lambda ref: process_reference(ReferenceTypeChoices.CLASS_INHERITANCE, ref[0], ref[1]), self.get_base_classes(start_line, end_line))))
        dependencies.extend(filter(None, map(lambda ref: process_reference(ReferenceTypeChoices.CLASS_COMPOSITION, ref[0], ref[1]), self.get_composition_relationships(start_line, end_line))))
        # dependencies.extend(filter(None, map(lambda ref: process_reference(ReferenceTypeChoices.METACLASS_REFERENCE, ref[0], ref[1]), self.get_metaclass_references(start_line, end_line))))
        dependencies.extend(filter(None, map(lambda ref: process_reference(ReferenceTypeChoices.CLASS_ATTRIBUTE_REFERENCE, ref[0], ref[1]), self.get_class_attribute_references(start_line, end_line))))

        dependencies.extend(filter(None, map(lambda ref: process_reference(ReferenceTypeChoices.STATIC_METHOD_CALL, ref[1], ref[2], parent_entity=ref[0]), self.get_static_method_calls(start_line, end_line))))
        dependencies.extend(filter(None, map(lambda ref: process_reference(ReferenceTypeChoices.FUNCTION_PARAM, ref[0], ref[1]), self.get_parameters_for_function(start_line, end_line))))

        dependencies.extend(filter(None, map(lambda ref: process_reference(ReferenceTypeChoices.FUNCTION_CALL, ref[0], "FUNCTION", ref[1]), self.get_regular_function_calls(start_line, end_line, skip_local_scope_functions=True))))
        # dependencies.extend(filter(None, map(lambda ref: process_reference(ReferenceTypeChoices.DECORATOR, ref[0], "FUNCTION", ref[1]), self.get_decorator_references(start_line, end_line))))

        return dependencies