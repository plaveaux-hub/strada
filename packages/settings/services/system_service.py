"""
System information and module registry service.

All functions are pure: take a Session, return data. No HTTP concerns.
Extracted from api/routes/auth.py admin_settings() route handler.
"""

import platform
from typing import Dict, Any

from sqlalchemy.orm import Session
from packages.core import __version__ as STRADA_VERSION


# ══════════════════════════════════════════════
# Module Registry
# ══════════════════════════════════════════════

# Static registry of STRADA modules with their metadata.
# Updated when modules are added or endpoints change.
_MODULE_REGISTRY: Dict[str, Dict[str, Any]] = {
    "glossary": {
        "label": "Glossary",
        "icon": "📖",
        "desc": "Business glossary with SKOS relations",
        "endpoints": 11,
        "tag": "glossary-api",
        "version": STRADA_VERSION,
        "status": "active",
    },
    "projects": {
        "label": "Projects",
        "icon": "📁",
        "desc": "Project lifecycle & versioning",
        "endpoints": 8,
        "tag": "projects-api",
        "version": STRADA_VERSION,
        "status": "active",
    },
    "matrices": {
        "label": "Matrices",
        "icon": "📊",
        "desc": "DOM scoring & node management",
        "endpoints": 10,
        "tag": "matrices-api",
        "version": STRADA_VERSION,
        "status": "active",
    },
    "settings": {
        "label": "Settings",
        "icon": "⚙️",
        "desc": "App configuration & user profiles",
        "endpoints": 9,
        "tag": "settings-api",
        "version": STRADA_VERSION,
        "status": "active",
    },
}


def get_module_registry() -> Dict[str, Dict[str, Any]]:
    """Return the full module registry."""
    return dict(_MODULE_REGISTRY)


def get_module_info(module_key: str) -> Dict[str, Any] | None:
    """Return info for a specific module, or None if not found."""
    return _MODULE_REGISTRY.get(module_key)


def get_total_endpoints() -> int:
    """Return total number of API v1 endpoints across all modules."""
    return sum(m["endpoints"] for m in _MODULE_REGISTRY.values())


# ══════════════════════════════════════════════
# System Info
# ══════════════════════════════════════════════

def get_system_info(db: Session) -> Dict[str, Any]:
    """
    Build system overview including version, stats, and platform info.

    Queries the database for counts of projects, users, and audit entries.
    """
    from core.models import Project, User, AuditLog
    from packages.core import __version__ as strada_version

    total_endpoints = get_total_endpoints()

    return {
        "version": strada_version,
        "python": platform.python_version(),
        "os": f"{platform.system()} {platform.release()}",
        "projects": db.query(Project).count(),
        "users": db.query(User).filter(User.active == True).count(),
        "audit_entries": db.query(AuditLog).count(),
        "total_endpoints": total_endpoints,
        "module_count": len(_MODULE_REGISTRY),
    }


# ══════════════════════════════════════════════
# About Info
# ══════════════════════════════════════════════

def get_about_info() -> Dict[str, Any]:
    """Return static about/description information for the About panel."""
    from packages.core import __version__ as strada_version

    return {
        "version": strada_version,
        "app_name": "STRADA",
        "full_name": "Strategic Trajectory and Risk Arbitration for Data Assets",
        "reference_model": "Data Operating Model (DOM)",
        "architecture": "Modular monorepo",
        "author": "Pascal Laveaux",
        "description": (
            "STRADA is a modular web application for strategic data management built on the "
            "Data Operating Model (DOM) framework. It enables organizations to assess, score, "
            "and visualize the alignment between business targets, critical capabilities, "
            "business processes, data capabilities, and their realizations."
        ),
        "highlights": [
            "4 scoring matrices (IMP, ICT, ICT, IDF) across 5 STRADA levels",
            "Business glossary with SKOS semantic relations and multilingual support",
            "DOM capability taxonomy with hybrid L2/L3 drill-down activation",
            "Project versioning (clone) with full deep copy and ID remapping",
            "Tenant-ready data model for future SaaS deployment",
            "REST API v1 with envelope format, pagination, and audit logging",
        ],
    }
