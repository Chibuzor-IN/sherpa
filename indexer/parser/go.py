import tree_sitter_go as tsgo

from tree_sitter import Language, Parser

from indexer.parser.base import TreeSitterParser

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
