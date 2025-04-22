import tree_sitter_javascript as tsjavascript
import tree_sitter_typescript as tstypescript

from tree_sitter import Language, Parser

from indexer.parser.base import TreeSitterParser

JS_LANGUAGE = Language(tsjavascript.language())
TS_LANGUAGE = Language(tstypescript.language_typescript())
TSX_LANGUAGE = Language(tstypescript.language_tsx())

class JavascriptParser(TreeSitterParser):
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

    parser = Parser(JS_LANGUAGE)

class TypescriptParser(TreeSitterParser):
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