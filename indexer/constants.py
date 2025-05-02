from django.db import models

class ReferenceTypeChoices(models.TextChoices):
    FUNCTION_CALL = 'function_call'
    DECORATOR = 'decorator'
    DIRECT_REFERENCE = 'direct_reference'
    NESTED_ENTITY = 'nested_entity'
    CLASS_VARIABLE = 'class_variable'
    METACLASS_REFERENCE = 'metaclass_reference'
    CLASS_INHERITANCE = 'class_inheritance'
    ENTITY_REFERENCE = 'entity_reference'

    # Type references
    TYPE_EXTENSION = 'type_extension'
    
