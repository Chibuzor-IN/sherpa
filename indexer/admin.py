from django.contrib import admin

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

admin.site.register(UserAPIKey)
admin.site.register(ProjectVisibility)
admin.site.register(Entity)
admin.site.register(Project)
admin.site.register(Reference)
admin.site.register(Conversation)
admin.site.register(ConversationTurn)
admin.site.register(FileMetadata)
