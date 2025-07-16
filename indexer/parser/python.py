import tree_sitter_python as tspython

from tree_sitter import Language, Parser

from indexer.parser.base import TreeSitterParser

PY_LANGUAGE = Language(tspython.language())


class PythonParser(TreeSitterParser):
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

    top_level_variable_query = PY_LANGUAGE.query(
        """
          (module
            (expression_statement
              (assignment
                left:[
                  (identifier) @variable.name
                  (tuple (identifier) @variable.name)
                ]
                right: (_) @variable.value)))
        """
    )

    identifier_query = PY_LANGUAGE.query(
        """
        (identifier) @identifier.name
        """
    )

    parser = Parser(PY_LANGUAGE)
