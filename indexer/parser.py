import tree_sitter_python as tspython

from tree_sitter import Language, Parser

from indexer.llm import LLM

PY_LANGUAGE = Language(tspython.language())
parser = Parser(PY_LANGUAGE)

class PythonParser:
    class_query = PY_LANGUAGE.query("""
        (
          (class_definition
            name: (identifier) @class.name
            superclasses: (argument_list)? @class.bases
            body: (block) @class.body
          )
        )
    """)

    function_query = PY_LANGUAGE.query("""
      (
        (function_definition
          name: (identifier) @function.name
          parameters: (parameters) @function.parameters
          body: (block) @function.body
        )
      )
    """)

    def __init__(self, file_path):
        data = None
        with open(file_path, 'r') as file:
            data = file.read()

        data = data.encode('utf-8')
        self.tree = parser.parse(data)
        self.file_lines = data.split(b'\n')
    
    
    def get_classes(self):
        # TODO: Collapse get_classes and get_functions into a single method
        captures = PythonParser.class_query.matches(self.tree.root_node)
        class_dicts = [capture[1] for capture in captures]
        parsed_classes = []
        for class_ in class_dicts:
            name = class_['class.name'][0].text.decode('utf-8')
            start_line = class_['class.name'][0].start_point[0] + 1
            end_line = class_['class.body'][0].end_point[0] + 1
            class_body = '\n'.join([line.decode('utf-8') for line in self.file_lines[start_line-1:end_line+1]])
            parsed_classes.append({
                'name': name,
                'start_line': start_line,
                'end_line': end_line,
                'definition': class_body,
                'summary': LLM.summarise_entity(name, 'class', class_body)
            })
        
        return parsed_classes

    
    def get_functions(self):
        captures = PythonParser.function_query.matches(self.tree.root_node)
        function_dicts = [capture[1] for capture in captures]
        parsed_functions = []
        for function in function_dicts:
            name = function['function.name'][0].text.decode('utf-8')
            start_line = function['function.name'][0].start_point[0] + 1
            end_line = function['function.body'][0].end_point[0] + 1
            self.tree
            function_body = '\n'.join([line.decode('utf-8') for line in self.file_lines[start_line-1:end_line+1]])
            parsed_functions.append({
                'name': name,
                'start_line': start_line,
                'end_line': end_line,
                'definition': function_body,
                'summary': LLM.summarise_entity(name, 'function', function_body)
            })

        return parsed_functions
    
    def get_imports(self):
        pass
    
    def get_top_level_variables(self):
        pass
    
    def get_code_blocks(self):
        pass
    
