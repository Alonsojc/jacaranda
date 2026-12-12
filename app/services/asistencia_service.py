"""Attendance evidence queries and atomic, retry-safe imports."""

from collections import OrderedDict
from datetime import date, datetime, time, timedelta, timezone
from itertools import groupby

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.core.time_utils import operation_datetime, operation_timezone
from app.models.asistencia import ChecadaAsistencia, SincronizacionAsistencia, VinculoAsistencia
from app.models.empleado import Empleado
from app.services.auditoria_service import registrar_evento
from app.services.crosschex_service import record_identity

MAX_QUERY_ROWS = 10000

# These two codes were confirmed with the Jacaranda EP30. Other codes can be
# customized in CrossChex and must not be inferred as an entry or exit.
MARK_TYPES = {128: "entrada", 129: "salida"}


def period_bounds(start: date, end: date, max_days: int = 31):
    if end < start or end == date.max or (end - start).days >= max_days:
        raise HTTPException(422, f"Selecciona un periodo de 1 a {max_days} días.")
    zone = operation_timezone()
    begin = datetime.combine(start, time.min, zone).astimezone(timezone.utc)
    finish = datetime.combine(end + timedelta(days=1), time.min, zone).astimezone(timezone.utc)
    return begin, finish


def employee_name(employee):
    return " ".join(v for v in (employee.nombre, employee.apellido_paterno, employee.apellido_materno) if v)


def import_records(db: Session, records, account, begin, end, omitted, user):
    # Uniqueness lives in the database, including concurrent requests/retries.
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    new = 0
    now = datetime.now(timezone.utc)
    for record in records:
        result = db.execute(insert(ChecadaAsistencia).values(
            identidad=record_identity(account, record), cuenta=account,
            numero_reloj=record.employee.workno,
            nombre_reloj=" ".join(v for v in (record.employee.first_name, record.employee.last_name) if v),
            fecha=record.checktime.astimezone(timezone.utc), tipo_original=record.checktype,
            dispositivo=record.device.serial_number, dispositivo_nombre=record.device.name,
            importado_en=now,
        ).on_conflict_do_nothing(index_elements=["identidad"]))
        new += result.rowcount
    repeated = len(records) - new
    sync = SincronizacionAsistencia(
        cuenta=account, desde=begin, hasta=end, nuevas=new, repetidas=repeated,
        omitidas_otro_equipo=omitted, usuario_id=user.id,
    )
    db.add(sync)
    registrar_evento(
        db, user.id, user.nombre, "sincronizar", "asistencia",
        datos_nuevos={"desde": begin, "hasta": end, "nuevas": new,
                      "repetidas": repeated, "omitidas_otro_equipo": omitted}, commit=False,
    )
    db.commit()
    return {"nuevas": new, "repetidas": repeated, "omitidas_otro_equipo": omitted}


def query_records(db, account, begin, end, search="", *, numbers=None):
    stmt = select(ChecadaAsistencia).where(
        ChecadaAsistencia.cuenta == account,
        ChecadaAsistencia.fecha >= begin, ChecadaAsistencia.fecha < end,
    )
    if numbers is not None:
        stmt = stmt.where(ChecadaAsistencia.numero_reloj.in_(numbers))
    if search:
        matching_people = select(ChecadaAsistencia.numero_reloj).where(
            ChecadaAsistencia.cuenta == account,
            ChecadaAsistencia.fecha >= begin, ChecadaAsistencia.fecha < end,
            ChecadaAsistencia.numero_reloj.contains(search, autoescape=True)
            | ChecadaAsistencia.nombre_reloj.icontains(search, autoescape=True),
        )
        stmt = stmt.where(ChecadaAsistencia.numero_reloj.in_(matching_people))
    rows = db.scalars(stmt.order_by(ChecadaAsistencia.fecha.desc(), ChecadaAsistencia.id.desc())
                      .limit(MAX_QUERY_ROWS + 1)).all()
    if len(rows) > MAX_QUERY_ROWS:
        raise HTTPException(422, "Demasiadas checadas. Reduce el periodo o filtra una persona.")
    links = dict(db.execute(select(VinculoAsistencia.numero_reloj, VinculoAsistencia.empleado_id)
                            .where(VinculoAsistencia.cuenta == account)).all())
    ids = set(links.values())
    employees = {e.id: e for e in db.scalars(select(Empleado).where(Empleado.id.in_(ids))).all()} if ids else {}
    result = []
    for row in rows:
        employee_id = links.get(row.numero_reloj)
        employee = employees.get(employee_id)
        result.append({
            "id": row.id, "numero_reloj": row.numero_reloj, "nombre_reloj": row.nombre_reloj,
            "empleado_id": employee_id, "empleado_nombre": employee_name(employee) if employee else None,
            "fecha": operation_datetime(row.fecha).isoformat(), "tipo_original": row.tipo_original,
            "tipo": MARK_TYPES.get(row.tipo_original, "desconocido"),
            "dispositivo": row.dispositivo, "dispositivo_nombre": row.dispositivo_nombre,
        })
    return result


def completed_intervals(records):
    """Sum unambiguous same-day entry/exit pairs; preserve uncertain evidence."""
    ordered = sorted(records, key=lambda row: datetime.fromisoformat(row["fecha"]).astimezone(timezone.utc))
    pending = None
    uncertain = False
    seconds = 0
    pairs = 0
    reasons = []

    def note(reason):
        if reason not in reasons:
            reasons.append(reason)

    for instant, same_time in groupby(
        ordered, key=lambda row: datetime.fromisoformat(row["fecha"]).astimezone(timezone.utc),
    ):
        events = list(same_time)
        if len(events) > 1:
            note("marcas_simultaneas")
            pending = None
            uncertain = True
            continue
        kind = MARK_TYPES.get(events[0]["tipo_original"], "desconocido")
        if kind == "desconocido":
            note("codigo_desconocido")
            pending = None
            uncertain = True
        elif kind == "entrada":
            if uncertain:
                note("secuencia_incierta")
            elif pending is not None:
                note("entrada_repetida")
                pending = None
                uncertain = True
            else:
                pending = instant
        elif uncertain:
            # An exit closes the ambiguous sequence, but not a billable pair.
            uncertain = False
        elif pending is None:
            note("salida_sin_entrada")
        else:
            seconds += int((instant - pending).total_seconds())
            pairs += 1
            pending = None
    if pending is not None:
        note("entrada_sin_salida")
    return {
        "segundos_completos": seconds if pairs else None,
        "estado_calculo": "revisar" if reasons else "sin_incidencias",
        "motivos_calculo": reasons,
    }


def daily_summary(records):
    days = OrderedDict()
    group_records: dict[tuple[str, str], list[dict]] = {}
    for record in records:
        key = (record["fecha"][:10], record["numero_reloj"])
        if key not in days:
            days[key] = {
                "dia": key[0], "numero_reloj": key[1], "nombre_reloj": record["nombre_reloj"],
                "empleado_id": record["empleado_id"], "empleado_nombre": record["empleado_nombre"],
                "primera": record["fecha"], "ultima": record["fecha"], "marcas": 0,
            }
            group_records[key] = []
        group = days[key]
        group_records[key].append(record)
        group["marcas"] += 1
        group["primera"] = min(group["primera"], record["fecha"], key=datetime.fromisoformat)
        group["ultima"] = max(group["ultima"], record["fecha"], key=datetime.fromisoformat)
    for key, group in days.items():
        if group["marcas"] == 1:
            group["ultima"] = None
        group.update(completed_intervals(group_records[key]))
    return list(days.values())
