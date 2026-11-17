import json

from django.core.management.base import BaseCommand, CommandError

from indexer.model_utils.graph_export import serialize_graph
from indexer.models import Project


class Command(BaseCommand):
    help = "Write a project's graph as JSON with keys 'nodes' and 'edges'."

    def add_arguments(self, parser):
        parser.add_argument("project_id", type=int)
        parser.add_argument(
            "--output", help="File to write the JSON to. Defaults to stdout."
        )

    def handle(self, *args, **options):
        project_id = options["project_id"]
        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            raise CommandError(f"Project {project_id} does not exist")

        graph = serialize_graph(project)
        graph_json = json.dumps(graph, indent=2)

        output = options.get("output")
        if not output:
            self.stdout.write(graph_json)
            return

        with open(output, "w") as output_file:
            output_file.write(graph_json)
        self.stdout.write(
            f"Wrote {len(graph['nodes'])} nodes and {len(graph['edges'])} edges "
            f"to {output}"
        )
