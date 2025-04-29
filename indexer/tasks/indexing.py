import asyncio

from background_task import background # type: ignore

from indexer.models import Project

@background()
def index_project(project_id: int):
    project = Project.objects.get(id=project_id)
    asyncio.run(project.parse_project())
    