from django.contrib import admin

from indexer.models import Entity, Project, ProjectVisibility, Reference, UserAPIKey

admin.site.register(UserAPIKey)
admin.site.register(ProjectVisibility)
admin.site.register(Entity)
admin.site.register(Project)
admin.site.register(Reference)
