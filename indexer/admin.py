from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils.html import format_html

from indexer.models import (
    Entity,
    FileMetadata,
    Project,
    ProjectVisibility,
    Reference,
    UserAPIKey,
    Conversation,
    ConversationTurn,
)
from indexer.model_utils.radial_layout import radial_layout

admin.site.register(UserAPIKey)
admin.site.register(ProjectVisibility)


@admin.register(Entity)
class EntityAdmin(admin.ModelAdmin):
    exclude = ("child_entities",)


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ("name", "language_type", "visualise_link")
    change_form_template = "admin/indexer/project/change_form.html"

    def get_urls(self):
        custom_urls = [
            path(
                "<int:object_id>/visualise/",
                self.admin_site.admin_view(self.visualise_view),
                name="indexer_project_visualise",
            ),
            path(
                "<int:object_id>/visualise/data/",
                self.admin_site.admin_view(self.visualise_data_view),
                name="indexer_project_visualise_data",
            ),
        ]
        return custom_urls + super().get_urls()

    @admin.display(description="Visualiser")
    def visualise_link(self, obj: Project):
        url = reverse("admin:indexer_project_visualise", args=[obj.pk])
        return format_html('<a href="{}">Visualise</a>', url)

    def _get_visible_project(self, request, object_id: int) -> Project:
        project = get_object_or_404(Project, pk=object_id)
        if not self.has_view_permission(request, project):
            raise PermissionDenied
        return project

    def visualise_view(self, request, object_id: int):
        project = self._get_visible_project(request, object_id)
        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "original": project,
            "title": f"Visualise {project.name}",
            "data_url": reverse(
                "admin:indexer_project_visualise_data", args=[project.pk]
            ),
        }
        return TemplateResponse(
            request, "admin/indexer/project/visualise.html", context
        )

    def visualise_data_view(self, request, object_id: int):
        project = self._get_visible_project(request, object_id)
        root = request.GET.get("root")
        centre_id = None
        if root is not None:
            try:
                centre_id = int(root)
            except ValueError:
                return HttpResponseBadRequest("root must be an entity id")
        try:
            layout = radial_layout(project, centre_id)
        except Entity.DoesNotExist:
            raise Http404(f"No community {root} in this project")
        return JsonResponse(layout)


admin.site.register(Reference)
admin.site.register(Conversation)
admin.site.register(ConversationTurn)
admin.site.register(FileMetadata)
