from django.contrib import admin

from .models import Entity, Project, Reference
# Register your models here.

admin.site.register(Entity)
admin.site.register(Project)
admin.site.register(Reference)
