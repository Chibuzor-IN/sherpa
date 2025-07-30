import tree_sitter_go as tsgo
import os

from tree_sitter import Language, Parser
from typing import Any, Dict, List

from indexer.parser.base import TreeSitterParser
from indexer.constants import ReferenceTypeChoices
from indexer.reference_finder import ReferenceFinder

GO_LANGUAGE = Language(tsgo.language())


class GoParser(TreeSitterParser):
    function_query = GO_LANGUAGE.query(
        """
        (
          (function_declaration
            name: (identifier) @function.name
            body: (block) @function.body
          )
        )
        """
    )

    struct_query = GO_LANGUAGE.query(
        """
        (
          (type_declaration
            (type_spec
              name: (type_identifier) @struct.name
              type: (struct_type
                (field_declaration_list) @struct.body
              )
            )
          )
        )
        """
    )

    type_query = GO_LANGUAGE.query(
        """
        (
          (type_declaration
            (type_spec
              name: (type_identifier) @type.name
              type: (_) @type.body
            )
          )
        )
        """
    )

    interface_query = GO_LANGUAGE.query(
        """
        (
          (type_declaration
            (type_spec
              name: (type_identifier) @interface.name
              type: (interface_type
                (method_spec_list) @interface.body
              )
            )
          )
        )
        """
    )

    top_level_variable_query = GO_LANGUAGE.query(
        """
        (
          (var_declaration
            (var_spec
              name: (identifier) @variable.name
              value: (_) @variable.value
            )
          )
        )
        """
    )

    identifier_query = GO_LANGUAGE.query(
        """
        (identifier) @identifier.name
        """
    )

    parser = Parser(GO_LANGUAGE)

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
        # Extract all references to the entity within Go files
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
                # Go-specific node types
                match node.type:
                    case "identifier" | "type_identifier":
                        reference_type = ReferenceTypeChoices.DIRECT_REFERENCE
                    case "call_expression":
                        # Function call
                        reference_type = (
                            ReferenceTypeChoices.FUNCTION_CALL
                            if entity_type == "function"
                            else ReferenceTypeChoices.DIRECT_REFERENCE
                        )
                    case "composite_literal":
                        # Struct initialization like Person{name: "John"}
                        if entity_type == "struct":
                            reference_type = ReferenceTypeChoices.DIRECT_REFERENCE
                    case "struct_type":
                        # Embedded struct or field type reference
                        reference_type = ReferenceTypeChoices.DIRECT_REFERENCE

                # Terminal nodes to determine the definition line number
                # Go-specific definition patterns
                terminal_node_types = {
                    "function_declaration",
                    "method_declaration",
                    "type_declaration",
                    "var_declaration",
                    "const_declaration",
                    "field_declaration",
                }

                if node.type in terminal_node_types:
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
