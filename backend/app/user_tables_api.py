"""HTTP endpoints for the tables people create on the Data page (app/user_tables.py)."""
from contextlib import contextmanager
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from . import conversation_store as store
from . import user_tables as ut
from .logging_config import log

router = APIRouter(prefix="/api/tables")
MAX_CSV_CHARS = 5_000_000


class ColumnSpec(BaseModel):
    name: str = Field(..., min_length=1, max_length=48)
    type: Literal["text", "integer", "decimal", "date", "boolean"] = "text"


class CreateTableRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=48)
    description: str = Field("", max_length=200)
    columns: List[ColumnSpec] = Field(default_factory=list, max_length=ut.MAX_COLUMNS)
    # When given, columns and rows come from the CSV instead.
    csv: Optional[str] = Field(None, max_length=MAX_CSV_CHARS)


class AlterTableRequest(BaseModel):
    action: Literal["rename", "describe", "add_column", "rename_column", "drop_column"]
    column: str = Field("", max_length=48)
    new_name: str = Field("", max_length=48)
    type: str = Field("text", max_length=20)
    description: str = Field("", max_length=200)


class AddRowsRequest(BaseModel):
    rows: List[Dict[str, Any]] = Field(default_factory=list, max_length=ut.MAX_IMPORT_ROWS)
    csv: Optional[str] = Field(None, max_length=MAX_CSV_CHARS)


class UpdateRowRequest(BaseModel):
    values: Dict[str, Any]


class DeleteRowsRequest(BaseModel):
    ids: List[int] = Field(..., min_length=1, max_length=1000)


class ConfirmRequest(BaseModel):
    confirm: str = Field(..., max_length=48)


@contextmanager
def _errors():
    if not ut.enabled():
        raise HTTPException(403, "Creating tables is switched off on this server (USER_TABLES_ENABLED).")
    try:
        yield
    except ut.NotFound as exc:
        raise HTTPException(404, str(exc))
    except ut.NotAllowed as exc:
        raise HTTPException(403, str(exc))
    except ut.TableError as exc:
        raise HTTPException(400, str(exc))


def _who(request: Request):
    return request.state.principal, request.state.role


def _audit(request: Request, action: str, detail: str) -> None:
    """Structure changes and bulk removals leave a trail, like other admin actions."""
    try:
        store.record_admin_access(*_who(request), action, detail)
    except Exception:
        log.exception("table audit logging failed")


def _public(table: ut.UserTable, request: Request) -> Dict[str, Any]:
    return {"name": table.name, "description": table.description, "row_count": ut.count(table),
            "columns": [{"name": n, "type": t} for n, t in table.columns], "updated_at": table.updated_at,
            "can_edit": ut.can_edit(table, *_who(request)), "hidden_in_chat": ut.chat_hidden_columns(table)}


@router.get("")
def list_tables(request: Request):
    if not ut.enabled():
        return {"enabled": False, "tables": []}
    return {"enabled": True, "tables": [_public(t, request) for t in ut.all_tables()]}


@router.post("", status_code=201)
def create_table(req: CreateTableRequest, request: Request):
    owner = request.state.principal
    with _errors():
        if req.csv is not None:
            table = ut.create_from_csv(req.name, req.csv, owner, req.description)
        else:
            table = ut.create(req.name, [(c.name, c.type) for c in req.columns], owner, req.description)
        _audit(request, "create table", table.name)
        return _public(table, request)


@router.patch("/{name}")
def alter_table(name: str, req: AlterTableRequest, request: Request):
    with _errors():
        table = ut.alter(name, req.action, *_who(request), column=req.column, new_name=req.new_name, kind=req.type,
                         description=req.description)
        _audit(request, f"alter table: {req.action}", f"{name} {req.column} {req.new_name}".strip())
        return _public(table, request)


@router.post("/{name}/drop")
def drop_table(name: str, req: ConfirmRequest, request: Request):
    with _errors():
        ut.drop(name, req.confirm, *_who(request))
        _audit(request, "drop table", name)
        return {"status": "deleted"}


@router.post("/{name}/truncate")
def truncate_table(name: str, req: ConfirmRequest, request: Request):
    with _errors():
        removed = ut.truncate(name, req.confirm, *_who(request))
        _audit(request, "truncate table", f"{name} rows={removed}")
        return {"status": "emptied", "removed": removed}


@router.get("/{name}/rows")
def get_rows(name: str, limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0),
             sort: str = Query("id", max_length=48), desc: bool = False):
    with _errors():
        return ut.read_rows(name, limit, offset, sort, desc)


@router.post("/{name}/rows", status_code=201)
def add_rows(name: str, req: AddRowsRequest, request: Request):
    with _errors():
        added = (ut.append_csv(name, req.csv, *_who(request)) if req.csv is not None
                 else ut.add_rows(name, req.rows, *_who(request)))
        return {"added": added}


@router.patch("/{name}/rows/{row_id}")
def update_row(name: str, row_id: int, req: UpdateRowRequest, request: Request):
    with _errors():
        return {"row": ut.update_row(name, row_id, req.values, *_who(request))}


@router.post("/{name}/rows/delete")
def delete_rows(name: str, req: DeleteRowsRequest, request: Request):
    with _errors():
        return {"deleted": ut.delete_rows(name, req.ids, *_who(request))}
