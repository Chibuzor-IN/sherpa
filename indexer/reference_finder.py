import asyncio
import heapq
import subprocess

from asyncio import Future, Queue
from typing import Dict, List, Tuple
from urllib.parse import unquote

from pylspclient import LspClient, LspEndpoint, JsonRpcEndpoint
from pylspclient.lsp_pydantic_strcuts import TextDocumentItem


class LSPWorker:
    worker_id: int = 0
    language_lsp_server_map = {
        "py": ["pylsp"],
        "js": ["typescript-language-server", "--stdio"],
        "ts": ["typescript-language-server", "--stdio"],
        "tsx": ["typescript-language-server", "--stdio"],
        "jsx": ["typescript-language-server", "--stdio"],
    }

    extension_to_language_id_map = {
        "ts": "typescript",
        "tsx": "typescriptreact",
        "js": "javascript",
        "jsx": "javascriptreact",
        "json": "json",
        "yaml": "yaml",
        "py": "python",
    }

    result_futures_map: Dict[Tuple[str, str, str], Future[list]] = {}
    queue: Queue = None
    process_queue_task: asyncio.Task = None
    known_file_paths: set = set()

    def __init__(
        self, worker_id: int, project_name: str, root_path: str, project_type: str
    ):
        self.worker_id = worker_id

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
        workspace_folders = [{"name": project_name, "uri": root_uri}]
        capabilities = {
            "textDocument": {
                "references": {"dynamicRegistration": True},
            }
        }
        self.lsp_client.initialize(
            self.process.pid,
            root_path,
            root_uri,
            None,
            capabilities,
            "off",
            workspace_folders,
        )
        self.lsp_client.initialized()
        self.queue = Queue()

    def index_file(self, file_path: str):
        file_extension = file_path.split(".")[-1]
        language_id = self.extension_to_language_id_map.get(file_extension, None)
        if not language_id:
            return

        try:
            with open(file_path, "rb") as f:
                text = f.read().decode("utf-8", errors="ignore")

            file_uri = f"file://{file_path}"

            self.lsp_client.didOpen(
                {"uri": file_uri, "languageId": language_id, "version": 1, "text": text}
            )
        except Exception as e:
            print(f"Error indexing file {file_path}: {e}")

    def get_symbols(self, file_path: str):
        file_uri = f"file://{file_path}"
        symbols = self.lsp_client.lsp_endpoint.call_method(
            "textDocument/documentSymbol", textDocument={"uri": file_uri}
        )

        return symbols

    def file_has_symbols(self, file_path: str):
        if file_path in self.known_file_paths:
            return True

        symbols = self.get_symbols(file_path)
        has_symbols = len(symbols) > 0
        if has_symbols:
            self.known_file_paths.add(file_path)

        return has_symbols

    def send_find_references_request(
        self,
        definition_full_path: str,
        definition_start_line_idx: int,
        definition_start_col_idx: int,
    ):
        # if not self.file_has_symbols(definition_full_path):
        #     self.index_file(definition_full_path)
        #     # The delay here is to ensure the LSP server has time to process the file.
        #     time.sleep(5)
        #     # TODO: Maybe switch this to an async call

        file_uri = f"file://{definition_full_path}"
        references = self.lsp_client.lsp_endpoint.call_method(
            "textDocument/references",
            textDocument={"uri": file_uri},
            position={
                "line": definition_start_line_idx,
                "character": definition_start_col_idx,
            },
            context={"includeDeclaration": False},
        )

        result = []
        for reference in references:
            reference_uri = reference["uri"]
            reference_line = reference["range"]["start"]["line"]
            reference_full_path = unquote(reference_uri[len("file://") :])
            result.append(
                (
                    reference_line,
                    reference_full_path,
                )
            )
        return result

    async def find_references(
        self,
        definition_full_path: str,
        definition_start_line_idx: int,
        definition_start_col_idx: int,
    ):
        if not self.process_queue_task:
            self.process_queue_task = asyncio.create_task(self.process_queue())

        task_key = (
            definition_full_path,
            definition_start_line_idx,
            definition_start_col_idx,
        )
        if task_key in self.result_futures_map:
            return await self.result_futures_map[task_key]

        loop = asyncio.get_event_loop()
        future: Future[list] = loop.create_future()
        self.result_futures_map[task_key] = future
        await self.queue.put(task_key)
        return await future

    async def process_queue(self):
        while True:
            task_key = await self.queue.get()
            (
                definition_full_path,
                definition_start_line_idx,
                definition_start_col_idx,
            ) = task_key
            try:
                references = self.send_find_references_request(
                    definition_full_path,
                    definition_start_line_idx,
                    definition_start_col_idx,
                )
                result_future = self.result_futures_map[task_key]
                result_future.set_result(references)
            except Exception as e:
                self.result_futures_map[task_key].set_exception(e)
            finally:
                del self.result_futures_map[task_key]

    def cleanup(self):
        self.lsp_client.shutdown()
        self.lsp_client.exit()
        self.process.terminate()
        if self.process_queue_task:
            self.process_queue_task.cancel()


class ReferenceFinder:
    root_path: str = ""
    project_name: str = ""
    project_type: str = ""
    workers: List[LSPWorker] = []
    file_path_to_worker_id_map: Dict[str, int] = {}
    worker_indexed_files_heap: List[Tuple[int, int]] = []

    def __init__(
        self,
        project_name: str,
        root_path: str,
        project_type: str,
        num_workers: int = 30,
    ):
        self.project_name = project_name
        self.project_type = project_type
        self.root_path = root_path
        server_command = LSPWorker.language_lsp_server_map.get(project_type)
        assert server_command, f"Unsupported project type: {project_type}"

        for i in range(num_workers):
            worker = LSPWorker(i + 1, project_name, root_path, project_type)
            self.workers.append(worker)
            self.worker_indexed_files_heap.append(
                (0, i + 1)
            )  # (number of indexed files, worker_id)

    def get_worker_for_path(self, file_path: str) -> LSPWorker:
        if file_path in self.file_path_to_worker_id_map:
            worker_id = self.file_path_to_worker_id_map[file_path]
            worker_index = worker_id - 1
            return self.workers[worker_index]

        # Find the worker with the least number of indexed files
        file_count, worker_id = heapq.heappop(self.worker_indexed_files_heap)
        worker_index = worker_id - 1

        worker = self.workers[worker_index]
        self.file_path_to_worker_id_map[file_path] = worker_id

        heapq.heappush(self.worker_indexed_files_heap, (file_count + 1, worker_id))
        return worker

    def index_file(self, file_path: str):
        worker = self.get_worker_for_path(file_path)
        worker.index_file(file_path)

    async def find_references(
        self,
        definition_full_path: str,
        definition_start_line_idx: int,
        definition_start_col_idx: int,
        retries=0,
    ):
        try:
            worker = self.get_worker_for_path(definition_full_path)
            if not worker.file_has_symbols(definition_full_path):
                self.index_file(definition_full_path)
                # Allow some time for the LSP server to process the file
                await asyncio.sleep(1)

            return await worker.find_references(
                definition_full_path,
                definition_start_line_idx,
                definition_start_col_idx,
            )
        except Exception as e:
            print(
                f"Error finding references in {definition_full_path} on worker {worker.worker_id}: {e} (retries: {retries})"
            )
            if retries < 3:
                self.clear_worker_state(worker.worker_id)
                return await self.find_references(
                    definition_full_path,
                    definition_start_line_idx,
                    definition_start_col_idx,
                    retries + 1,
                )

            raise e

    async def find_definition(
        self,
        reference_full_path: str,
        reference_start_line_idx: int,
        reference_start_col_idx: int,
    ):
        worker = self.get_worker_for_path(reference_full_path)
        if not worker.file_has_symbols(reference_full_path):
            self.index_file(reference_full_path)
            # Allow some time for the LSP server to process the file
            await asyncio.sleep(1)

        file_uri = f"file://{reference_full_path}"
        definition = worker.lsp_client.lsp_endpoint.call_method(
            "textDocument/definition",
            textDocument={"uri": file_uri},
            position={
                "line": reference_start_line_idx,
                "character": reference_start_col_idx,
            },
        )

        if not definition:
            return None

        definition_uri = definition[0]["uri"]
        definition_line = definition[0]["range"]["start"]["line"]
        return (unquote(definition_uri[len("file://") :]), definition_line)

    def clear_worker_state(self, worker_id: int):
        worker_index = worker_id - 1
        worker = self.workers[worker_index]
        new_worker = LSPWorker(
            worker_id, self.project_name, worker.root_path, self.project_type
        )
        worker.cleanup()
        self.workers[worker_index] = new_worker

    def cleanup(self):
        for worker in self.workers:
            worker.cleanup()
        self.workers.clear()
