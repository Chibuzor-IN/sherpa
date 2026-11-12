from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db.models import Prefetch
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
from indexer.serializers import ProjectSerializer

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
        ]
        return custom_urls + super().get_urls()

    @admin.display(description="Visualiser")
    def visualise_link(self, obj: Project):
        url = reverse("admin:indexer_project_visualise", args=[obj.pk])
        return format_html('<a href="{}">Visualise</a>', url)

    def visualise_view(self, request, object_id: int):
        # Prefetch everything the serializer touches and skip the large embedding
        # columns, otherwise big projects issue several queries per entity.
        entities_qs = Entity.objects.defer(
            "description_embedding", "description_summary_embedding"
        ).prefetch_related(
            Prefetch(
                "references",
                queryset=Reference.objects.only(
                    "id", "from_entity_id", "to_entity_id", "type", "description"
                ).order_by("id"),
            ),
            Prefetch("parent_entities", queryset=Entity.objects.only("id")),
            Prefetch(
                "child_entities", queryset=Entity.objects.only("id").order_by("id")
            ),
        )
        project = get_object_or_404(
            Project.objects.prefetch_related(
                Prefetch("entities", queryset=entities_qs)
            ),
            pk=object_id,
        )
        if not self.has_view_permission(request, project):
            raise PermissionDenied

        entity_admin_url = reverse("admin:indexer_entity_change", args=[0]).replace(
            "/0/", "/{id}/"
        )
        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "original": project,
            "title": f"Visualise {project.name}",
            "visualiser_data": {
                "project": ProjectSerializer(project).data,
                "entity_admin_url": entity_admin_url,
            },
        }
        return TemplateResponse(
            request, "admin/indexer/project/visualise.html", context
        )


admin.site.register(Reference)
admin.site.register(Conversation)
admin.site.register(ConversationTurn)
admin.site.register(FileMetadata)
