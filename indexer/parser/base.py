import asyncio
import os
import stack_graph

from typing import Any, Dict, List

from indexer.constants import ReferenceTypeChoices

from tree_sitter import Parser

from indexer.llm import LLM

class TreeSitterParser:
    class_query = None
    function_query = None
    top_level_variable_query = None
    interface_query = None

    parser: Parser = None

    def __init__(self, file_path):
        data = None
        with open(file_path, "r") as file:
            data = file.read()

        data = data.encode("utf-8")
        self.tree = self.parser.parse(data)
        self.source_code = data
        self.file_lines = data.split(b"\n")
    
    def get_lines(self, start_line: int, end_line: int) -> str:
        start_line = max(1, start_line)
        line_bytes = self.file_lines[start_line - 1 : end_line + 1]
        lines = "\n".join(
            [line.decode("utf-8") for line in line_bytes]
        )

        return lines
        
    async def get_classes(self):
        # TODO: Collapse get_classes and get_functions into a single method
        captures = self.class_query.matches(self.tree.root_node)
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
        captures = self.function_query.matches(self.tree.root_node)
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
    
    async def get_top_level_variables(self):
        # This method is supposed to return all the variables defined in the file
        # that are not nested under any other entity
        captures = self.top_level_variable_query.matches(self.tree.root_node)
        variable_dicts = [capture[1] for capture in captures]

        async def process_variable_data(var_data):
            name = var_data["variable.name"][0].text.decode("utf-8")
            start_line = var_data["variable.name"][0].start_point[0] + 1
            end_line = var_data["variable.value"][0].end_point[0] + 1
            variable_value = "\n".join(
                [
                    line.decode("utf-8")
                    for line in self.file_lines[start_line - 1 : end_line + 1]
                ]
            )
            return {
                    "name": name,
                    "start_line": start_line,
                    "end_line": end_line,
                    "definition": variable_value,
                    "full_description": await LLM.summarise_entity(name, "variable", variable_value),
                }
        tasks = map(process_variable_data, variable_dicts)
        parsed_variables = await asyncio.gather(*tasks)
        
        return parsed_variables
    
    async def get_interfaces(self):
        # TODO: Abstract the get_* methods into a single method
        # and have some way to register the getters for each entity type
        # And consider separating the CST parsing from the node summarisation
        if not self.interface_query:
            return []
        
        captures = self.interface_query.matches(self.tree.root_node)
        interface_dicts = [capture[1] for capture in captures]

        async def process_interface_data(interface_data):
            name = interface_data["interface.name"][0].text.decode("utf-8")
            start_line = interface_data["interface.name"][0].start_point[0] + 1
            end_line = interface_data["interface.body"][0].end_point[0] + 1
            interface_body = "\n".join(
                [
                    line.decode("utf-8")
                    for line in self.file_lines[start_line - 1 : end_line + 1]
                ]
            )
            return {
                    "name": name,
                    "start_line": start_line,
                    "end_line": end_line,
                    "definition": interface_body,
                    "full_description": await LLM.summarise_entity(name, "interface", interface_body),
                }
        
        tasks = map(process_interface_data, interface_dicts)
        parsed_interfaces = await asyncio.gather(*tasks)
        return parsed_interfaces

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
        parsers: Dict[str, TreeSitterParser] = {}
        for reference in references:
            (name, line_idx, reference_rel_path) = reference
            if name == 'self':
                # We want to skip references via the self keyword
                # as we'd cover those relationships explicitly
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
