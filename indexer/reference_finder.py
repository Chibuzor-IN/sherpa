import os
import subprocess
import time

from urllib.parse import unquote

from pylspclient import LspClient, LspEndpoint, JsonRpcEndpoint
from pylspclient.lsp_pydantic_strcuts import TextDocumentItem

class ReferenceFinder:
  language_lsp_server_map = {
      'py': ['pylsp'],
      'js': ['typescript-language-server', '--stdio'],
      'ts': ['typescript-language-server', '--stdio'],
      'tsx': ['typescript-language-server', '--stdio'],
      'jsx': ['typescript-language-server', '--stdio'],
  }

  extension_to_language_id_map = {
    'ts': 'typescript',
    'tsx': 'typescriptreact',
    'js': 'javascript',
    'jsx': 'javascriptreact',
    'json': 'json',
    'yaml': 'yaml',
    'py': 'python'
}

  def __init__(self, project_name: str, root_path: str, project_type: str):
      server_command = self.language_lsp_server_map.get(project_type)
      assert server_command, f"Unsupported project type: {project_type}"

      self.root_path = root_path
      self.server_command = server_command
      self.process = subprocess.Popen(
          server_command,
          stdin=subprocess.PIPE,
          stdout=subprocess.PIPE,
          stderr=subprocess.PIPE,
      )
      json_rpc_endpoint = JsonRpcEndpoint(self.process.stdin, self.process.stdout)
      lsp_endpoint = LspEndpoint(json_rpc_endpoint, timeout=5)
      self.lsp_client = LspClient(lsp_endpoint)
      root_uri = f"file://{root_path}"
      workspace_folders = [{'name': project_name, 'uri': root_uri}]
      capabilities = {'textDocument': {
        'references': {
          'dynamicRegistration': True
        },   
      }}
      self.lsp_client.initialize(
        self.process.pid,
        root_path,
        root_uri,
        None,
        capabilities,
        "off",
        workspace_folders
      )
      self.lsp_client.initialized()

  def index_project(self):
      self.index_folder(self.root_path)
  
  def index_folder(self, folder_path: str):
      dir_items = [item for item in os.listdir(folder_path)]
      for item in dir_items:
          item_path = os.path.join(folder_path, item)
          if os.path.isdir(item_path):
              self.index_folder(item_path)
          else:
              self.index_file(item_path)
  
  def index_file(self, file_path: str):
      file_extension = file_path.split('.')[-1]
      language_id = self.extension_to_language_id_map.get(file_extension, None)
      if not language_id:
          return
      
      try:
          with open(file_path, 'rb') as f:
              text = f.read().decode('utf-8', errors='ignore')

          file_uri = f"file://{file_path}"
          
          self.lsp_client.didOpen({
              "uri": file_uri,
              "languageId": language_id,
              "version": 1,
              "text": text
          })
      except Exception as e:
          print(f"Error indexing file {file_path}: {e}")

  def get_symbols(self, file_path: str):
      file_uri = f"file://{file_path}"
      symbols = self.lsp_client.lsp_endpoint.call_method("textDocument/documentSymbol", textDocument={"uri": file_uri})

      return symbols
  
  def file_has_symbols(self, file_path: str):
      symbols = self.get_symbols(file_path)
      return len(symbols) > 0

  def find_references(self, definition_full_path: str, definition_start_line_idx: int, definition_start_col_idx: int):
      if not self.file_has_symbols(definition_full_path):
          self.index_file(definition_full_path)
          # The delay here is to ensure the LSP server has time to process the file.
          time.sleep(5)
          # TODO: Maybe switch this to an async call

      file_uri = f"file://{definition_full_path}"
      references = self.lsp_client.lsp_endpoint.call_method("textDocument/references", textDocument={
              "uri": file_uri
          }, position={
              "line": definition_start_line_idx,
              "character": definition_start_col_idx
          }, context={
              "includeDeclaration": False
      })

      result = []
      for reference in references:
          reference_uri = reference['uri']
          reference_line = reference['range']['start']['line']
          reference_full_path = unquote(reference_uri[len('file://'):])
          result.append((
              reference_line,
              reference_full_path,
          ))
      return result

  def cleanup(self):
      self.lsp_client.shutdown()
      self.lsp_client.exit()
