import asyncio

from django.conf import settings

from background_task import background # type: ignore

from indexer.models import Project

@background(queue=settings.DEFAULT_BACKGROUND_TASK_QUEUE)
def index_project(project_id: int):
    project = Project.objects.get(id=project_id)
    asyncio.run(project.parse_project())
    