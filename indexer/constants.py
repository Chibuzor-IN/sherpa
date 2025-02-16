from django.db import models

class ReferenceTypeChoices(models.TextChoices):
    CLASS_METHOD = 'class_method'
    CLASS_COMPOSITION = 'class_composition'
    TYPE_ANNOTATION = 'type_annotation'
    CLASS_ATTRIBUTE_REFERENCE = 'class_attribute_reference'
    METACLASS_REFERENCE = 'metaclass_reference'
    CLASS_VARIABLE = 'class_variable'
    NESTED_ENTITY = 'nested_entity'
    CLASS_INHERITANCE = 'class_inheritance'
    FUNCTION_PARAM = 'function_param'
    ENTITY_REFERENCE = 'entity_reference'
    STATIC_METHOD_CALL = 'static_method_call'
    FUNCTION_CALL = 'function_call'
    DECORATOR = 'decorator'
