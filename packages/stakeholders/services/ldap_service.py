"""
ldap_service — Active Directory / LDAP sync for Stakeholders (v0.23)

Supports:
    - OpenLDAP
    - Microsoft Active Directory (via ldap3)
    - Azure AD (via simple bind or LDAPS)

Config per project (stored in project settings or a dedicated table):
    {
        "server":       "ldap.company.com",
        "port":         389,          # 636 for LDAPS
        "use_ssl":      false,
        "use_tls":      true,         # STARTTLS
        "bind_dn":      "cn=svc-strada,ou=service,dc=company,dc=com",
        "bind_password": "...",       # stored encrypted
        "base_dn":      "ou=users,dc=company,dc=com",
        "filter":       "(objectClass=person)",
        "scope":        "subtree",    # subtree | onelevel | base
        "attr_map": {
            "full_name":    "cn",
            "job_title":    "title",
            "department":   "department",
            "email":        "mail",
            "phone":        "telephoneNumber",
            "external_id":  "employeeID",
            "manager_dn":   "manager"
        },
        "page_size":    200
    }

The attr_map lets admins map any LDAP attribute to a Stakeholder field.
"""

import logging
from typing import Optional

from sqlalchemy.orm import Session

logger = logging.getLogger("strada.stakeholders.ldap")

# Default attribute map (AD conventions)
DEFAULT_ATTR_MAP = {
    "full_name":   "cn",
    "job_title":   "title",
    "department":  "department",
    "email":       "mail",
    "phone":       "telephoneNumber",
    "external_id": "employeeID",
    "manager_dn":  "manager",
}


def _require_ldap3():
    try:
        import ldap3
        return ldap3
    except ImportError:
        raise RuntimeError(
            "ldap3 is required for LDAP sync. "
            "Install it with: pip install ldap3"
        )


def test_connection(config: dict) -> dict:
    """
    Test LDAP connectivity with the given config.

    Returns {"ok": True, "message": "..."} or {"ok": False, "error": "..."}
    """
    try:
        ldap3 = _require_ldap3()
    except RuntimeError as e:
        return {"ok": False, "error": str(e)}
    try:
        server = ldap3.Server(
            config["server"],
            port=int(config.get("port", 389)),
            use_ssl=bool(config.get("use_ssl", False)),
            get_info=ldap3.ALL,
            connect_timeout=10,
        )
        conn = ldap3.Connection(
            server,
            user=config.get("bind_dn", ""),
            password=config.get("bind_password", ""),
            auto_bind=ldap3.AUTO_BIND_TLS_BEFORE_BIND
                      if config.get("use_tls") else ldap3.AUTO_BIND_NO_TLS,
        )
        info = server.info
        return {
            "ok":      True,
            "message": f"Connected to {config['server']}. "
                       f"Vendor: {info.vendor_name if info else 'unknown'}",
        }
    except Exception as e:
        return {"ok": False, "error": "LDAP sync failed — check connection settings"}


def _fetch_entries(config: dict) -> list[dict]:
    """
    Pull all matching entries from LDAP.
    Returns list of raw attribute dicts.
    """
    ldap3 = _require_ldap3()

    attr_map: dict = {**DEFAULT_ATTR_MAP, **config.get("attr_map", {})}
    ldap_attrs = list({v for v in attr_map.values() if v})

    server = ldap3.Server(
        config["server"],
        port=int(config.get("port", 389)),
        use_ssl=bool(config.get("use_ssl", False)),
        connect_timeout=30,
    )
    auto_bind = (
        ldap3.AUTO_BIND_TLS_BEFORE_BIND
        if config.get("use_tls")
        else ldap3.AUTO_BIND_NO_TLS
    )
    conn = ldap3.Connection(
        server,
        user=config.get("bind_dn", ""),
        password=config.get("bind_password", ""),
        auto_bind=auto_bind,
    )

    scope_map = {
        "subtree":  ldap3.SUBTREE,
        "onelevel": ldap3.LEVEL,
        "base":     ldap3.BASE,
    }
    scope = scope_map.get(config.get("scope", "subtree"), ldap3.SUBTREE)
    page_size = int(config.get("page_size", 200))

    entries = []
    conn.search(
        search_base=config["base_dn"],
        search_filter=config.get("filter", "(objectClass=person)"),
        search_scope=scope,
        attributes=ldap_attrs,
        paged_size=page_size,
    )
    entries.extend(conn.entries)

    # Handle paged results
    cookie = conn.result.get("controls", {}).get(
        "1.2.840.113556.1.4.319", {}
    ).get("value", {}).get("cookie")

    while cookie:
        conn.search(
            search_base=config["base_dn"],
            search_filter=config.get("filter", "(objectClass=person)"),
            search_scope=scope,
            attributes=ldap_attrs,
            paged_size=page_size,
            paged_cookie=cookie,
        )
        entries.extend(conn.entries)
        cookie = conn.result.get("controls", {}).get(
            "1.2.840.113556.1.4.319", {}
        ).get("value", {}).get("cookie")

    conn.unbind()

    # Convert ldap3 entries to plain dicts
    result = []
    for e in entries:
        row = {"_dn": e.entry_dn}
        for field, attr in attr_map.items():
            val = e[attr].value if attr in e else None
            if isinstance(val, list):
                val = val[0] if val else None
            row[field] = str(val).strip() if val else None
        result.append(row)
    return result


def sync_stakeholders(
    db: Session,
    *,
    project_id: int,
    config: dict,
    created_by: Optional[int] = None,
    dry_run: bool = False,
) -> dict:
    """
    Pull users from LDAP and upsert into stakeholders table.

    Matching key: external_id (employeeID) if present, otherwise email,
    otherwise full_name (case-insensitive).

    Returns stats dict: {created, updated, skipped, errors, total_fetched}
    """
    from core.models import Stakeholder, OrgUnit

    try:
        raw_entries = _fetch_entries(config)
    except Exception as e:
        return {"ok": False, "error": f"LDAP fetch failed: {e}"}

    created = updated = skipped = 0
    errors: list[str] = []

    # Pre-load existing stakeholders for this project
    existing_by_ext: dict[str, "Stakeholder"] = {}
    existing_by_email: dict[str, "Stakeholder"] = {}
    existing_by_name: dict[str, "Stakeholder"] = {}
    for sk in db.query(Stakeholder).filter(Stakeholder.project_id == project_id).all():
        if sk.external_id:
            existing_by_ext[sk.external_id.lower()] = sk
        if sk.email:
            existing_by_email[sk.email.lower()] = sk
        existing_by_name[sk.full_name.lower()] = sk

    # Pre-load / create department OrgUnits
    dept_cache: dict[str, int] = {}
    def _get_ou(dept_name: str) -> Optional[int]:
        if not dept_name:
            return None
        key = dept_name.lower()
        if key in dept_cache:
            return dept_cache[key]
        ou = (
            db.query(OrgUnit)
            .filter(
                OrgUnit.project_id == project_id,
                OrgUnit.type == "department",
            )
            .all()
        )
        match = next((o for o in ou if o.name.lower() == key), None)
        if match:
            dept_cache[key] = match.id
            return match.id
        # Create
        new_ou = OrgUnit(
            project_id = project_id,
            name       = dept_name,
            type       = "department",
            source     = "ldap",
            status     = "active",
        )
        if not dry_run:
            db.add(new_ou)
            db.flush()
            dept_cache[key] = new_ou.id
            return new_ou.id
        return None

    for entry in raw_entries:
        full_name = (entry.get("full_name") or "").strip()[:200]
        if not full_name:
            skipped += 1
            continue

        ext_id = (entry.get("external_id") or "").strip()[:200] or None
        email  = (entry.get("email") or "").strip()[:320] or None

        # Find existing match
        match: Optional["Stakeholder"] = None
        if ext_id and ext_id.lower() in existing_by_ext:
            match = existing_by_ext[ext_id.lower()]
        elif email and email.lower() in existing_by_email:
            match = existing_by_email[email.lower()]
        elif full_name.lower() in existing_by_name:
            match = existing_by_name[full_name.lower()]

        dept  = (entry.get("department") or "").strip() or None
        ou_id = _get_ou(dept) if dept else None

        try:
            if match:
                match.full_name   = full_name
                match.job_title   = (entry.get("job_title") or match.job_title or "").strip()[:200] or None
                match.department  = dept or match.department
                match.org_unit_id = ou_id or match.org_unit_id
                match.email       = email or match.email
                match.phone       = (entry.get("phone") or match.phone or "").strip()[:50] or None
                match.external_id = ext_id or match.external_id
                match.source      = "ldap"
                if not dry_run:
                    db.flush()
                # Update caches
                if ext_id:
                    existing_by_ext[ext_id.lower()] = match
                if email:
                    existing_by_email[email.lower()] = match
                existing_by_name[full_name.lower()] = match
                updated += 1
            else:
                sk = Stakeholder(
                    project_id   = project_id,
                    full_name    = full_name,
                    job_title    = (entry.get("job_title") or "").strip()[:200] or None,
                    data_role    = "Other",
                    department   = dept,
                    org_unit_id  = ou_id,
                    email        = email,
                    phone        = (entry.get("phone") or "").strip()[:50] or None,
                    external_id  = ext_id,
                    source       = "ldap",
                    confidence   = 1.0,
                    status       = "active",
                    created_by   = created_by,
                )
                if not dry_run:
                    db.add(sk)
                    db.flush()
                    if ext_id:
                        existing_by_ext[ext_id.lower()] = sk
                    if email:
                        existing_by_email[email.lower()] = sk
                    existing_by_name[full_name.lower()] = sk
                created += 1

        except Exception as e:
            errors.append(f"Entry {full_name!r}: {e}")
            skipped += 1

    if not dry_run:
        db.commit()

    logger.info(
        "LDAP sync project=%d: created=%d updated=%d skipped=%d errors=%d",
        project_id, created, updated, skipped, len(errors),
    )
    return {
        "ok":            True,
        "created":       created,
        "updated":       updated,
        "skipped":       skipped,
        "errors":        errors,
        "total_fetched": len(raw_entries),
    }
