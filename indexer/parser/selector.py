from indexer.parser.base import TreeSitterParser
from indexer.parser.go import GoParser
from indexer.parser.js import JSXParser, TSXParser
from indexer.parser.python import PythonParser


class DynamicParserSelector:
    extension_parser_map = {
        "py": PythonParser,
        "js": JSXParser,
        "ts": TSXParser,
        "jsx": JSXParser,
        "tsx": TSXParser,
        "go": GoParser,
    }

    parser_class = None

    @classmethod
    def select_parser(cls, file_full_path: str) -> TreeSitterParser | None:
        extension = cls.get_extension(file_full_path)
        parser_class = cls.extension_parser_map.get(extension, None)
        if not parser_class:
            return None

        return parser_class(file_full_path)

    @classmethod
    def get_extension(cls, file_full_path: str):
        return file_full_path.split(".")[-1]

    @classmethod
    def is_supported_extension(cls, file_full_path: str):
        extension = file_full_path.split(".")[-1]
        return extension in cls.extension_parser_map
