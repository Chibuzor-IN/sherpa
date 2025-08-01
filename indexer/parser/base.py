import asyncio
import os

from typing import Any, Dict, List, Tuple

from indexer.constants import ReferenceTypeChoices

from tree_sitter import Parser, Node as TreeSitterNode, Query

from indexer.reference_finder import ReferenceFinder


class TreeSitterParser:
    class_query: Query = None
    function_query: Query = None
    top_level_variable_query: Query = None
    interface_query: Query = None
    struct_query: Query = None
    type_query: Query = None
    identifier_query: Query = None

    parser: Parser = None
    file_path: str = None

    def __init__(self, file_path):
        data = None
        with open(file_path, "r") as file:
            data = file.read()

        data = data.encode("utf-8")
        self.tree = self.parser.parse(data)
        self.source_code = data
        self.file_lines = data.split(b"\n")
        self.file_path = file_path

    def get_lines(self, start_line: int, end_line: int) -> str:
        start_line = max(1, start_line)
        line_bytes = self.file_lines[start_line - 1 : end_line + 1]
        lines = "\n".join([line.decode("utf-8") for line in line_bytes])

        return lines

    def get_classes(self):
        if not self.class_query:
            return []

        captures = self.class_query.matches(self.tree.root_node)
        class_dicts = [capture[1] for capture in captures]

        def process_class_data(class_data):
            name = class_data["class.name"][0].text.decode("utf-8")
            start_line = class_data["class.name"][0].start_point[0] + 1
            end_line = class_data["class.body"][0].end_point[0] + 1
            start_col = class_data["class.name"][0].start_point[1] + 1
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
                "start_col": start_col,
                "definition": class_body,
            }

        parsed_classes = list(map(process_class_data, class_dicts))
        return parsed_classes

    def get_functions(self):
        if not self.function_query:
            return []

        captures = self.function_query.matches(self.tree.root_node)
        function_dicts = [capture[1] for capture in captures]

        def process_function_data(func_data):
            name = func_data["function.name"][0].text.decode("utf-8")
            start_line = func_data["function.name"][0].start_point[0] + 1
            end_line = func_data["function.body"][0].end_point[0] + 1
            start_col = func_data["function.name"][0].start_point[1] + 1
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
                "start_col": start_col,
                "definition": function_body,
            }

        parsed_functions = list(map(process_function_data, function_dicts))
        return parsed_functions

    def get_top_level_variables(self):
        # This method is supposed to return all the variables defined in the file
        # that are not nested under any other entity
        if not self.top_level_variable_query:
            return []

        captures = self.top_level_variable_query.matches(self.tree.root_node)
        variable_dicts = [capture[1] for capture in captures]

        def process_variable_data(var_data):
            name = var_data["variable.name"][0].text.decode("utf-8")
            start_line = var_data["variable.name"][0].start_point[0] + 1
            end_line = var_data["variable.value"][0].end_point[0] + 1
            start_col = var_data["variable.name"][0].start_point[1] + 1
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
                "start_col": start_col,
                "definition": variable_value,
            }

        parsed_variables = list(map(process_variable_data, variable_dicts))
        return parsed_variables

    def get_interfaces(self):
        # TODO: Abstract the get_* methods into a single method
        # and have some way to register the getters for each entity type
        # And consider separating the CST parsing from the node summarisation
        if not self.interface_query:
            return []

        captures = self.interface_query.matches(self.tree.root_node)
        interface_dicts = [capture[1] for capture in captures]

        def process_interface_data(interface_data):
            name = interface_data["interface.name"][0].text.decode("utf-8")
            start_line = interface_data["interface.name"][0].start_point[0] + 1
            end_line = interface_data["interface.body"][0].end_point[0] + 1
            start_col = interface_data["interface.name"][0].start_point[1] + 1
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
                "start_col": start_col,
                "definition": interface_body,
            }

        parsed_interfaces = list(map(process_interface_data, interface_dicts))
        return parsed_interfaces

    def get_structs(self):
        if not self.struct_query:
            return []

        captures = self.struct_query.matches(self.tree.root_node)
        struct_dicts = [capture[1] for capture in captures]

        def process_struct_data(struct_data):
            name = struct_data["struct.name"][0].text.decode("utf-8")
            start_line = struct_data["struct.name"][0].start_point[0] + 1
            end_line = struct_data["struct.body"][0].end_point[0] + 1
            start_col = struct_data["struct.name"][0].start_point[1] + 1
            struct_body = "\n".join(
                [
                    line.decode("utf-8")
                    for line in self.file_lines[start_line - 1 : end_line + 1]
                ]
            )
            return {
                "name": name,
                "start_line": start_line,
                "end_line": end_line,
                "start_col": start_col,
                "definition": struct_body,
            }

        parsed_structs = list(map(process_struct_data, struct_dicts))
        return parsed_structs

    def get_types(self):
        if not self.type_query:
            return []

        captures = self.type_query.matches(self.tree.root_node)
        type_dicts = [capture[1] for capture in captures]

        def process_type_data(type_data):
            name = type_data["type.name"][0].text.decode("utf-8")
            start_line = type_data["type.name"][0].start_point[0] + 1
            end_line = type_data["type.body"][0].end_point[0] + 1
            start_col = type_data["type.name"][0].start_point[1] + 1
            type_body = "\n".join(
                [
                    line.decode("utf-8")
                    for line in self.file_lines[start_line - 1 : end_line + 1]
                ]
            )
            return {
                "name": name,
                "start_line": start_line,
                "end_line": end_line,
                "start_col": start_col,
                "definition": type_body,
            }

        parsed_types = list(map(process_type_data, type_dicts))
        return parsed_types

    @classmethod
    def find_node_by_position_and_text(
        cls, node, target_row: int, target_text: str, source_bytes: bytes
    ) -> TreeSitterNode:
        """
        Recursively search the AST for a node starting at the given row whose text matches target_text.
        """
        if node.start_point[0] == target_row:
            node_text = source_bytes[node.start_byte : node.end_byte].decode("utf8")
            if node_text == target_text:
                return node
        for child in node.children:
            result = cls.find_node_by_position_and_text(
                child, target_row, target_text, source_bytes
            )
            if result:
                return result
        return None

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
        # Here we will extract all references to the entity within the file
        # And return the reference type and the line number of the definition of the referring entity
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

            # TODO: Check to see if lsp will return the actual name in the reference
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
                # We break on some of the non-terminal nodes as their
                # children are the terminal nodes that contain the actual
                # referring entity
                match node.type:
                    case "attribute" | "identifier":
                        reference_type = ReferenceTypeChoices.DIRECT_REFERENCE
                    case "call":
                        # This can be a function call or a class instantiation
                        reference_type = (
                            ReferenceTypeChoices.FUNCTION_CALL
                            if entity_type == "function"
                            else ReferenceTypeChoices.DIRECT_REFERENCE
                        )
                    case "argument_list":
                        if (
                            entity_type == "class"
                            and node.parent
                            and node.parent.type == "class_definition"
                        ):
                            reference_type = ReferenceTypeChoices.CLASS_INHERITANCE
                    case "decorator":
                        reference_type = ReferenceTypeChoices.DECORATOR
                        break

                # Terminal nodes to determine the definition line number
                if (
                    node.type == "class_definition"
                    or node.type == "function_definition"
                ):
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
                data.append(
                    {
                        "reference_type": reference_type,
                        "definition_line_number": definition_line_number,
                        "definition_rel_path": reference_rel_path,
                    }
                )

        return data

    async def get_referenced_entities_in_block(
        self,
        reference_finder: ReferenceFinder,
        block_start_line_idx: int,
        block_end_line_idx: int,
    ) -> List[Tuple[str, int] | None]:
        """
        Get all the entities that are referenced within a block of code.
        The block is defined by the start and end line indices.
        """
        lines = self.get_lines(block_start_line_idx + 1, block_end_line_idx + 1)
        tree = self.parser.parse(lines.encode("utf-8"))

        identifier_captures = self.identifier_query.matches(tree.root_node)
        identifier_capture_dicts = [capture[1] for capture in identifier_captures]
        block_identifiers = [
            (
                self.file_path,
                identifier["identifier.name"][0].text.decode("utf-8"),
                identifier["identifier.name"][0].start_point[0],
                identifier["identifier.name"][0].start_point[1],
            )
            for identifier in identifier_capture_dicts
        ]

        tasks = []
        for reference_full_path, _, start_line_idx, start_col_idx in block_identifiers:
            # The identifiers we get here are relative to the block
            # So we need to offset the line index by the block start line index
            tasks.append(
                asyncio.create_task(
                    reference_finder.find_definition(
                        reference_full_path,
                        start_line_idx + block_start_line_idx,
                        start_col_idx,
                    )
                )
            )

        results = await asyncio.gather(*tasks)

        return results
