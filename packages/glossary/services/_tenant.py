"""
Tenant filtering helper — migration compatibility.

During migration, monolith models don't have tenant_id.
This helper applies tenant filters only when the column exists.
After migration, when all models have tenant_id, this becomes a simple pass-through.
"""

from sqlalchemy.orm import Query


def has_tenant_column(model_class) -> bool:
    """Check if an ORM model has a tenant_id column."""
    return hasattr(model_class, 'tenant_id') and hasattr(model_class.__table__.c, 'tenant_id')


def filter_by_tenant(query: Query, model_class, tenant_id: str) -> Query:
    """Apply tenant filter only if the model supports it."""
    if tenant_id and has_tenant_column(model_class):
        return query.filter(model_class.tenant_id == tenant_id)
    return query


def set_tenant(entity, tenant_id: str) -> None:
    """Set tenant_id on an entity if the model supports it."""
    if has_tenant_column(type(entity)):
        entity.tenant_id = tenant_id


def get_tenant(entity, default: str = "default") -> str:
    """Get tenant_id from an entity, or return default if not supported."""
    if has_tenant_column(type(entity)):
        return entity.tenant_id or default
    return default
