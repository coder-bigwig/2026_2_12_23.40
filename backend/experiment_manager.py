# experiment_manager.py - 实验管理核心API

from fastapi import FastAPI, HTTPException, Depends, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse, PlainTextResponse
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field
from typing import List, Optional, Dict, Tuple
from datetime import datetime, timezone
from enum import Enum
import csv
import html
import hashlib
import io
import json
import mimetypes
import re
import requests
import shutil
import time
import uuid
import os
from urllib.parse import quote, parse_qs, urlparse, unquote
import zipfile
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

app = FastAPI(title="福州理工学院AI编程实践教学平台 - 实验管理API")

# JupyterHub multi-tenant integration:
# - Internal URL is used for Hub API and proxied single-user API calls from containers.
# - Public URL is returned to browser iframes.
JUPYTERHUB_INTERNAL_URL = os.getenv("JUPYTERHUB_INTERNAL_URL", "http://jupyterhub:8000").rstrip("/")
# Prefer same-origin reverse-proxy path to avoid cross-origin cookie/WebSocket auth mismatches.
JUPYTERHUB_PUBLIC_URL = os.getenv("JUPYTERHUB_PUBLIC_URL", "/jupyter").rstrip("/")
JUPYTERHUB_API_TOKEN = os.getenv("JUPYTERHUB_API_TOKEN", "").strip()
JUPYTERHUB_REQUEST_TIMEOUT_SECONDS = float(os.getenv("JUPYTERHUB_REQUEST_TIMEOUT_SECONDS", "10"))
JUPYTERHUB_START_TIMEOUT_SECONDS = float(os.getenv("JUPYTERHUB_START_TIMEOUT_SECONDS", "60"))

# 教师账号列表
TEACHER_ACCOUNTS = [
    'teacher_001',
    'teacher_002',
    'teacher_003',
    'teacher_004',
    'teacher_005'
]

def is_teacher(username: str) -> bool:
    """判断用户是否为教师"""
    return username in TEACHER_ACCOUNTS


DEFAULT_PASSWORD = "123456"
UPLOAD_DIR = "/app/uploads"
USER_REGISTRY_FILE = os.path.join(UPLOAD_DIR, "user_registry.json")
RESOURCE_REGISTRY_FILE = os.path.join(UPLOAD_DIR, "resource_registry.json")
EXPERIMENT_REGISTRY_FILE = os.path.join(UPLOAD_DIR, "experiment_registry.json")
COURSE_REGISTRY_FILE = os.path.join(UPLOAD_DIR, "course_registry.json")
ATTACHMENT_REGISTRY_FILE = os.path.join(UPLOAD_DIR, "attachment_registry.json")
AI_SHARED_CONFIG_FILE = os.path.join(UPLOAD_DIR, "ai_shared_config.json")
SEED_MARKER_FILE = os.path.join(UPLOAD_DIR, ".seed_defaults_v1")  # legacy filename (kept for backward compat)
TEXT_PREVIEW_CHAR_LIMIT = 20000
ALLOWED_RESOURCE_EXTENSIONS = {
    ".pdf",
    ".doc",
    ".docx",
    ".md",
    ".markdown",
    ".txt",
    ".csv",
    ".json",
    ".ppt",
    ".pptx",
    ".xls",
    ".xlsx",
}
TEMPLATE_HEADERS = ["学号", "姓名", "班级", "单位名称", "手机号", "入学年级"]
LEGACY_TEMPLATE_HEADERS = TEMPLATE_HEADERS[:5]
DEFAULT_ADMISSION_YEAR_OPTIONS = ["2020", "2021", "2022", "2023", "2024", "2025", "2026", "2027", "2028"]
CLASS_TEMPLATE_HEADERS = ["入学年级", "专业", "班级"]
DEFAULT_AI_SHARED_CONFIG = {
    "api_key": "",
    "chat_model": "deepseek-chat",
    "reasoner_model": "deepseek-reasoner",
    "base_url": "https://api.deepseek.com",
    "system_prompt": "你是福州理工学院AI编程实践教学平台小助手。请使用简洁、准确、教学友好的中文回答。"
}

os.makedirs(UPLOAD_DIR, exist_ok=True)


def _read_seed_marker() -> Tuple[int, dict]:
    """Return (version, payload). Version 0 means not seeded.

    Legacy marker content was a plain timestamp string; treat that as version 1.
    """
    if not os.path.exists(SEED_MARKER_FILE):
        return 0, {}

    try:
        with open(SEED_MARKER_FILE, "r", encoding="utf-8") as file_obj:
            raw = (file_obj.read() or "").strip()
    except OSError as exc:
        print(f"Failed to read seed marker: {exc}")
        return 1, {}

    if not raw:
        return 1, {}

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return 1, {"legacy": True, "raw": raw}

    if isinstance(payload, dict):
        version = payload.get("version", 1)
        try:
            version = int(version)
        except (TypeError, ValueError):
            version = 1
        return version, payload

    return 1, {}


def _write_seed_marker(version: int, payload: Optional[dict] = None):
    data = {"version": int(version), "updated_at": datetime.now().isoformat()}
    if payload:
        data.update(payload)

    tmp_path = f"{SEED_MARKER_FILE}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as file_obj:
        json.dump(data, file_obj, ensure_ascii=False, indent=2)
    os.replace(tmp_path, SEED_MARKER_FILE)


def _empty_notebook_json() -> dict:
    return {"cells": [], "metadata": {}, "nbformat": 4, "nbformat_minor": 5}


def _jupyterhub_enabled() -> bool:
    return bool(JUPYTERHUB_INTERNAL_URL and JUPYTERHUB_API_TOKEN)


def _hub_api_url(path: str) -> str:
    normalized = (path or "").strip()
    if not normalized.startswith("/"):
        normalized = f"/{normalized}"
    return f"{JUPYTERHUB_INTERNAL_URL}{normalized}"


def _hub_headers(extra: Optional[dict] = None) -> dict:
    headers = {"Authorization": f"token {JUPYTERHUB_API_TOKEN}"} if JUPYTERHUB_API_TOKEN else {}
    if extra:
        headers.update(extra)
    return headers


def _hub_request(method: str, path: str, **kwargs) -> requests.Response:
    headers = kwargs.pop("headers", None)
    timeout = kwargs.pop("timeout", JUPYTERHUB_REQUEST_TIMEOUT_SECONDS)
    allow_redirects = kwargs.pop("allow_redirects", False)
    return requests.request(
        method,
        _hub_api_url(path),
        headers=_hub_headers(headers),
        timeout=timeout,
        allow_redirects=allow_redirects,
        **kwargs,
    )


def _ensure_hub_user_exists(username: str) -> bool:
    user = _normalize_text(username)
    if not user or not _jupyterhub_enabled():
        return False

    try:
        resp = _hub_request("GET", f"/hub/api/users/{quote(user)}")
        if resp.status_code == 200:
            return True
        if resp.status_code != 404:
            print(f"JupyterHub user lookup failed ({resp.status_code}): {resp.text[:200]}")
            return False
    except requests.RequestException as exc:
        print(f"JupyterHub user lookup error: {exc}")
        return False

    try:
        create_resp = _hub_request("POST", f"/hub/api/users/{quote(user)}")
        if create_resp.status_code in {201, 200}:
            return True
        if create_resp.status_code == 409:
            return True
        print(f"JupyterHub user create failed ({create_resp.status_code}): {create_resp.text[:200]}")
    except requests.RequestException as exc:
        print(f"JupyterHub user create error: {exc}")

    return False


def _ensure_user_server_running(username: str) -> bool:
    user = _normalize_text(username)
    if not user or not _jupyterhub_enabled():
        return False

    if not _ensure_hub_user_exists(user):
        return False

    try:
        resp = _hub_request("POST", f"/hub/api/users/{quote(user)}/server")
        # 201/202: started, 409: already running
        if resp.status_code not in {201, 202, 409}:
            # Some JupyterHub versions return 400 with a message when the server is already running.
            if resp.status_code == 400:
                try:
                    payload = resp.json() or {}
                except ValueError:
                    payload = {}
                message = str(payload.get("message") or payload.get("detail") or resp.text or "")
                if "already running" in message.lower():
                    resp = None
                else:
                    print(f"JupyterHub spawn failed ({resp.status_code}): {message[:200]}")
                    return False
            else:
                print(f"JupyterHub spawn failed ({resp.status_code}): {resp.text[:200]}")
                return False
    except requests.RequestException as exc:
        print(f"JupyterHub spawn error: {exc}")
        return False

    deadline = time.time() + max(5.0, JUPYTERHUB_START_TIMEOUT_SECONDS)
    while time.time() < deadline:
        try:
            status = _hub_request("GET", f"/hub/api/users/{quote(user)}")
            if status.status_code != 200:
                time.sleep(1)
                continue
            payload = status.json()
            pending = payload.get("pending")
            if pending:
                time.sleep(1)
                continue

            server_field = payload.get("server")
            if server_field:
                return True

            servers = payload.get("servers")
            if isinstance(servers, dict):
                for srv in servers.values():
                    if srv:
                        if isinstance(srv, dict) and srv.get("pending"):
                            continue
                        return True
        except Exception:
            pass
        time.sleep(1)

    return False


def _create_short_lived_user_token(username: str, expires_in: int = 3600) -> Optional[str]:
    user = _normalize_text(username)
    if not user or not _jupyterhub_enabled():
        return None
    if not _ensure_hub_user_exists(user):
        return None

    try:
        resp = _hub_request(
            "POST",
            f"/hub/api/users/{quote(user)}/tokens",
            # Restrict scope to only allow accessing this user's server via the proxy.
            json={
                "note": "training-platform",
                "expires_in": int(expires_in),
                "scopes": [f"access:servers!user={user}"],
            },
        )
        if resp.status_code not in {200, 201}:
            print(f"JupyterHub create token failed ({resp.status_code}): {resp.text[:200]}")
            return None
        return (resp.json() or {}).get("token")
    except requests.RequestException as exc:
        print(f"JupyterHub create token error: {exc}")
        return None


def _user_contents_url(username: str, path: str) -> str:
    user = _normalize_text(username)
    normalized_path = (path or "").lstrip("/")
    encoded_path = quote(normalized_path, safe="/")
    return f"{JUPYTERHUB_INTERNAL_URL}/user/{quote(user)}/api/contents/{encoded_path}"


def _user_contents_request(username: str, token: str, method: str, path: str, **kwargs) -> requests.Response:
    headers = kwargs.pop("headers", None) or {}
    headers = {**headers, "Authorization": f"token {token}"}
    timeout = kwargs.pop("timeout", JUPYTERHUB_REQUEST_TIMEOUT_SECONDS)
    allow_redirects = kwargs.pop("allow_redirects", False)
    return requests.request(
        method,
        _user_contents_url(username, path),
        headers=headers,
        timeout=timeout,
        allow_redirects=allow_redirects,
        **kwargs,
    )


def _append_token(url: str, token: Optional[str]) -> str:
    if not token:
        return url
    separator = "&" if "?" in url else "?"
    return f"{url}{separator}token={quote(token)}"


def _build_user_lab_url(username: str, path: Optional[str] = None, token: Optional[str] = None) -> str:
    user = _normalize_text(username)
    if not user:
        return ""

    if path:
        encoded_path = quote(path, safe="/")
        base = f"{JUPYTERHUB_PUBLIC_URL}/user/{quote(user)}/lab/tree/{encoded_path}"
    else:
        base = f"{JUPYTERHUB_PUBLIC_URL}/user/{quote(user)}/lab"

    return _append_token(base, token)

# CORS配置
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ==================== 数据模型 ====================

class DifficultyLevel(str, Enum):
    BEGINNER = "初级"
    INTERMEDIATE = "中级"
    ADVANCED = "高级"

class ExperimentStatus(str, Enum):
    NOT_STARTED = "未开始"
    IN_PROGRESS = "进行中"
    SUBMITTED = "已提交"
    GRADED = "已评分"

class Experiment(BaseModel):
    id: str = None
    course_id: Optional[str] = None
    course_name: str = "Python程序设计"
    title: str
    description: Optional[str] = None
    difficulty: DifficultyLevel = DifficultyLevel.BEGINNER
    tags: List[str] = []
    notebook_path: Optional[str] = None
    resources: dict = {"cpu": 1.0, "memory": "2G", "storage": "1G"}
    deadline: Optional[datetime] = None
    created_at: datetime = None
    created_by: str
    published: bool = True  # 是否发布给学生
    
    class Config:
        json_encoders = {
            datetime: lambda v: v.isoformat()
        }

class StudentExperiment(BaseModel):
    id: str = None
    experiment_id: str
    student_id: str
    status: ExperimentStatus = ExperimentStatus.NOT_STARTED
    start_time: Optional[datetime] = None
    submit_time: Optional[datetime] = None
    notebook_content: Optional[str] = None
    score: Optional[float] = None
    ai_feedback: Optional[str] = None
    teacher_comment: Optional[str] = None

class SubmitExperimentRequest(BaseModel):
    notebook_content: str


class LoginRequest(BaseModel):
    username: str
    password: str


class StudentPasswordChangeRequest(BaseModel):
    student_id: str
    old_password: str
    new_password: str


class CourseCreateRequest(BaseModel):
    name: str
    description: Optional[str] = ""
    teacher_username: str


class CourseUpdateRequest(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    teacher_username: str


class ClassCreateRequest(BaseModel):
    name: str
    teacher_username: str


class CourseRecord(BaseModel):
    id: str
    name: str
    description: Optional[str] = ""
    created_by: str
    created_at: datetime
    updated_at: datetime


class ClassRecord(BaseModel):
    id: str
    name: str
    created_by: str
    created_at: datetime


class StudentRecord(BaseModel):
    student_id: str
    username: str
    real_name: str
    class_name: str
    admission_year: str = ""
    organization: str
    phone: str
    role: str = "student"
    password_hash: str
    created_at: datetime
    updated_at: datetime


class PDFAnnotation(BaseModel):
    id: str
    teacher_username: str
    content: str
    created_at: datetime


class StudentSubmissionPDF(BaseModel):
    id: str
    student_exp_id: str
    experiment_id: str
    student_id: str
    filename: str
    file_path: str
    content_type: str
    size: int
    created_at: datetime
    viewed: bool = False
    viewed_at: Optional[datetime] = None
    viewed_by: Optional[str] = None
    reviewed: bool = False
    reviewed_at: Optional[datetime] = None
    reviewed_by: Optional[str] = None
    annotations: List[PDFAnnotation] = Field(default_factory=list)


class PDFAnnotationCreateRequest(BaseModel):
    teacher_username: str
    content: str


class ResourceFile(BaseModel):
    id: str
    filename: str
    file_path: str
    file_type: str
    content_type: str
    size: int
    created_at: datetime
    created_by: str

# ==================== 模拟数据库 ====================
# 生产环境应使用 PostgreSQL + SQLAlchemy

experiments_db = {}
courses_db: Dict[str, CourseRecord] = {}
student_experiments_db = {}
classes_db: Dict[str, ClassRecord] = {}
students_db: Dict[str, StudentRecord] = {}
submission_pdfs_db: Dict[str, StudentSubmissionPDF] = {}
resource_files_db: Dict[str, ResourceFile] = {}
ai_shared_config_db: Dict[str, str] = dict(DEFAULT_AI_SHARED_CONFIG)


def _hash_password(password: str) -> str:
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


def _normalize_text(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _normalize_admission_year(value) -> str:
    raw = _normalize_text(value)
    if not raw:
        return ""
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) == 4 and digits.startswith("20"):
        return digits
    if len(digits) == 2:
        return f"20{digits}"
    return ""


def _infer_admission_year(student_id: str) -> str:
    normalized_student_id = _normalize_text(student_id)
    if len(normalized_student_id) >= 2 and normalized_student_id[:2].isdigit():
        return f"20{normalized_student_id[:2]}"
    return ""


def _format_admission_year_label(admission_year: str) -> str:
    normalized = _normalize_admission_year(admission_year)
    return f"{normalized}级" if normalized else ""


def _build_class_name(admission_year: str, major_name: str, class_name: str) -> str:
    normalized_year = _normalize_admission_year(admission_year)
    normalized_major = _normalize_text(major_name)
    normalized_class = _normalize_text(class_name)
    if not (normalized_year and normalized_major and normalized_class):
        return ""
    return f"{normalized_year}级{normalized_major}{normalized_class}"


def _ensure_teacher(teacher_username: str):
    if not is_teacher(teacher_username):
        raise HTTPException(status_code=403, detail="权限不足")


def _ensure_student(student_id: str):
    normalized_student_id = _normalize_text(student_id)
    if not normalized_student_id or normalized_student_id not in students_db:
        raise HTTPException(status_code=404, detail="学生不存在")


def _is_known_user(username: str) -> bool:
    normalized = _normalize_text(username)
    if not normalized:
        return False
    return is_teacher(normalized) or normalized in students_db


def _normalize_ai_shared_config(raw: Optional[dict]) -> dict:
    payload = raw or {}
    chat_model = _normalize_text(payload.get("chat_model")) or DEFAULT_AI_SHARED_CONFIG["chat_model"]
    reasoner_model = _normalize_text(payload.get("reasoner_model")) or DEFAULT_AI_SHARED_CONFIG["reasoner_model"]
    base_url = _normalize_text(payload.get("base_url")) or DEFAULT_AI_SHARED_CONFIG["base_url"]
    system_prompt = _normalize_text(payload.get("system_prompt")) or DEFAULT_AI_SHARED_CONFIG["system_prompt"]
    api_key = _normalize_text(payload.get("api_key"))

    return {
        "api_key": api_key[:512],
        "chat_model": chat_model[:120],
        "reasoner_model": reasoner_model[:120],
        "base_url": base_url[:500].rstrip("/") or DEFAULT_AI_SHARED_CONFIG["base_url"],
        "system_prompt": system_prompt[:4000],
    }


def _save_ai_shared_config():
    tmp_path = f"{AI_SHARED_CONFIG_FILE}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as file_obj:
        json.dump(ai_shared_config_db, file_obj, ensure_ascii=False, indent=2)
    os.replace(tmp_path, AI_SHARED_CONFIG_FILE)


def _load_ai_shared_config():
    ai_shared_config_db.clear()
    ai_shared_config_db.update(DEFAULT_AI_SHARED_CONFIG)

    if not os.path.exists(AI_SHARED_CONFIG_FILE):
        return

    try:
        with open(AI_SHARED_CONFIG_FILE, "r", encoding="utf-8") as file_obj:
            payload = json.load(file_obj) or {}
        ai_shared_config_db.update(_normalize_ai_shared_config(payload))
    except Exception as exc:
        print(f"Failed to load ai shared config: {exc}")


def _class_to_dict(record: ClassRecord) -> dict:
    payload = record.dict()
    payload["created_at"] = record.created_at.isoformat()
    return payload


def _student_to_dict(record: StudentRecord) -> dict:
    payload = record.dict()
    payload["created_at"] = record.created_at.isoformat()
    payload["updated_at"] = record.updated_at.isoformat()
    return payload


def _save_user_registry():
    payload = {
        "classes": [_class_to_dict(item) for item in classes_db.values()],
        "students": [_student_to_dict(item) for item in students_db.values()],
    }
    tmp_path = f"{USER_REGISTRY_FILE}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as file_obj:
        json.dump(payload, file_obj, ensure_ascii=False, indent=2)
    os.replace(tmp_path, USER_REGISTRY_FILE)


def _load_user_registry():
    classes_db.clear()
    students_db.clear()

    if not os.path.exists(USER_REGISTRY_FILE):
        return

    try:
        with open(USER_REGISTRY_FILE, "r", encoding="utf-8") as file_obj:
            payload = json.load(file_obj)
    except Exception as exc:
        print(f"Failed to load user registry: {exc}")
        return

    for item in payload.get("classes", []):
        try:
            record = ClassRecord(**item)
            classes_db[record.id] = record
        except Exception as exc:
            print(f"Invalid class record skipped: {exc}")

    for item in payload.get("students", []):
        try:
            record = StudentRecord(**item)
            if not record.admission_year:
                record.admission_year = _infer_admission_year(record.student_id)
            students_db[record.student_id] = record
        except Exception as exc:
            print(f"Invalid student record skipped: {exc}")


def _resource_to_dict(record: ResourceFile) -> dict:
    payload = record.dict()
    payload["created_at"] = record.created_at.isoformat()
    return payload


def _save_resource_registry():
    payload = {
        "items": [_resource_to_dict(item) for item in resource_files_db.values()],
    }
    tmp_path = f"{RESOURCE_REGISTRY_FILE}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as file_obj:
        json.dump(payload, file_obj, ensure_ascii=False, indent=2)
    os.replace(tmp_path, RESOURCE_REGISTRY_FILE)


def _load_resource_registry():
    resource_files_db.clear()
    if not os.path.exists(RESOURCE_REGISTRY_FILE):
        return

    try:
        with open(RESOURCE_REGISTRY_FILE, "r", encoding="utf-8") as file_obj:
            payload = json.load(file_obj)
    except Exception as exc:
        print(f"Failed to load resource registry: {exc}")
        return

    for item in payload.get("items", []):
        try:
            record = ResourceFile(**item)
            if os.path.exists(record.file_path):
                resource_files_db[record.id] = record
        except Exception as exc:
            print(f"Invalid resource record skipped: {exc}")


def _course_to_dict(record: CourseRecord) -> dict:
    payload = record.dict()
    payload["created_at"] = record.created_at.isoformat()
    payload["updated_at"] = record.updated_at.isoformat()
    return payload


def _save_course_registry():
    payload = {
        "courses": [_course_to_dict(item) for item in courses_db.values()],
    }
    tmp_path = f"{COURSE_REGISTRY_FILE}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as file_obj:
        json.dump(payload, file_obj, ensure_ascii=False, indent=2)
    os.replace(tmp_path, COURSE_REGISTRY_FILE)


def _load_course_registry():
    courses_db.clear()
    if not os.path.exists(COURSE_REGISTRY_FILE):
        return

    try:
        with open(COURSE_REGISTRY_FILE, "r", encoding="utf-8") as file_obj:
            payload = json.load(file_obj)
    except Exception as exc:
        print(f"Failed to load course registry: {exc}")
        return

    for item in payload.get("courses", []):
        try:
            record = CourseRecord(**item)
            courses_db[record.id] = record
        except Exception as exc:
            print(f"Invalid course record skipped: {exc}")


def _resolve_course_name(item: Experiment) -> str:
    explicit = _normalize_text(getattr(item, "course_name", ""))
    if explicit:
        return explicit

    notebook_path = _normalize_text(getattr(item, "notebook_path", ""))
    first_segment = next((seg for seg in notebook_path.split("/") if seg), "")
    if first_segment and first_segment.lower() != "course":
        return first_segment

    return "Python程序设计"


def _find_teacher_course_by_name(teacher_username: str, course_name: str) -> Optional[CourseRecord]:
    normalized_teacher = _normalize_text(teacher_username)
    normalized_name = _normalize_text(course_name).lower()
    if not normalized_teacher or not normalized_name:
        return None

    for item in courses_db.values():
        if _normalize_text(item.created_by) != normalized_teacher:
            continue
        if _normalize_text(item.name).lower() == normalized_name:
            return item
    return None


def _create_course_record(name: str, teacher_username: str, description: str = "") -> CourseRecord:
    now = datetime.now()
    record = CourseRecord(
        id=str(uuid.uuid4()),
        name=_normalize_text(name) or "未命名课程",
        description=_normalize_text(description),
        created_by=_normalize_text(teacher_username),
        created_at=now,
        updated_at=now,
    )
    courses_db[record.id] = record
    return record


def _list_course_experiments(course: CourseRecord) -> List[Experiment]:
    normalized_teacher = _normalize_text(course.created_by)
    normalized_course_id = _normalize_text(course.id)
    normalized_course_name = _normalize_text(course.name).lower()

    return [
        item
        for item in experiments_db.values()
        if _normalize_text(item.created_by) == normalized_teacher
        and (
            _normalize_text(item.course_id) == normalized_course_id
            or (
                not _normalize_text(item.course_id)
                and _resolve_course_name(item).lower() == normalized_course_name
            )
        )
    ]


def _resolve_or_create_teacher_course(
    teacher_username: str,
    course_name: str,
    requested_course_id: Optional[str] = None,
) -> Tuple[CourseRecord, bool]:
    normalized_teacher = _normalize_text(teacher_username)
    normalized_name = _normalize_text(course_name) or "Python程序设计"
    normalized_requested_id = _normalize_text(requested_course_id)

    if normalized_requested_id:
        course = courses_db.get(normalized_requested_id)
        if not course:
            raise HTTPException(status_code=404, detail="课程不存在")
        if _normalize_text(course.created_by) != normalized_teacher:
            raise HTTPException(status_code=403, detail="不能使用其他教师创建的课程")
        return course, False

    existing = _find_teacher_course_by_name(normalized_teacher, normalized_name)
    if existing:
        return existing, False

    return _create_course_record(normalized_name, normalized_teacher), True


def _sync_courses_from_experiments():
    experiments_changed = False
    courses_changed = False
    latest_activity: Dict[str, datetime] = {}

    for exp in experiments_db.values():
        teacher_username = _normalize_text(exp.created_by)
        if not teacher_username:
            continue

        course_name = _resolve_course_name(exp)
        requested_course_id = _normalize_text(exp.course_id)
        course_record: Optional[CourseRecord] = None

        if requested_course_id:
            candidate = courses_db.get(requested_course_id)
            if candidate and _normalize_text(candidate.created_by) == teacher_username:
                course_record = candidate

        if course_record is None:
            course_record = _find_teacher_course_by_name(teacher_username, course_name)

        if course_record is None:
            course_record = _create_course_record(course_name, teacher_username)
            courses_changed = True

        if exp.course_id != course_record.id:
            exp.course_id = course_record.id
            experiments_changed = True

        if _normalize_text(exp.course_name) != _normalize_text(course_record.name):
            exp.course_name = course_record.name
            experiments_changed = True

        ts = exp.created_at or datetime.now()
        previous = latest_activity.get(course_record.id)
        if previous is None or ts > previous:
            latest_activity[course_record.id] = ts

    for course_id, latest_ts in latest_activity.items():
        course = courses_db.get(course_id)
        if not course:
            continue
        if course.updated_at is None or latest_ts > course.updated_at:
            course.updated_at = latest_ts
            courses_changed = True

    if experiments_changed:
        _save_experiment_registry()
    if courses_changed:
        _save_course_registry()


def _experiment_to_dict(record: Experiment) -> dict:
    return jsonable_encoder(record)


def _save_experiment_registry():
    payload = {
        "experiments": [_experiment_to_dict(item) for item in experiments_db.values()],
    }
    tmp_path = f"{EXPERIMENT_REGISTRY_FILE}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as file_obj:
        json.dump(payload, file_obj, ensure_ascii=False, indent=2)
    os.replace(tmp_path, EXPERIMENT_REGISTRY_FILE)


def _load_experiment_registry():
    experiments_db.clear()
    if not os.path.exists(EXPERIMENT_REGISTRY_FILE):
        return

    try:
        with open(EXPERIMENT_REGISTRY_FILE, "r", encoding="utf-8") as file_obj:
            payload = json.load(file_obj)
    except Exception as exc:
        print(f"Failed to load experiment registry: {exc}")
        return

    for item in payload.get("experiments", []):
        try:
            record = Experiment(**item)
            if record.id:
                experiments_db[record.id] = record
        except Exception as exc:
            print(f"Invalid experiment skipped: {exc}")


def _get_experiment_by_notebook_path(notebook_path: str) -> Optional[Experiment]:
    needle = _normalize_text(notebook_path)
    if not needle:
        return None
    for exp in experiments_db.values():
        if _normalize_text(exp.notebook_path) == needle:
            return exp
    return None


def _ensure_default_experiments() -> bool:
    """Idempotently seed default experiments when missing."""
    from datetime import timedelta

    seeds = [
        {
            "title": "Python 基础语法练习",
            "description": "本实验旨在帮助你熟悉 Python 的基本语法，包括变量、数据类型、控制流等。",
            "difficulty": "初级",
            "tags": ["Python", "基础", "语法"],
            "notebook_path": "course/python-basics.ipynb",
            "resources": {"cpu": 1.0, "memory": "1G", "storage": "512M"},
            "deadline": datetime.now() + timedelta(days=7),
            "created_by": "teacher_001",
            "published": True,
        },
        {
            "title": "Pandas 数据分析入门",
            "description": "学习使用 Pandas 库进行基本的数据处理和分析操作，包括 DataFrame 的创建、索引、过滤等。",
            "difficulty": "中级",
            "tags": ["Data Science", "Pandas", "数据分析"],
            "notebook_path": "course/pandas-intro.ipynb",
            "resources": {"cpu": 1.0, "memory": "2G", "storage": "1G"},
            "deadline": datetime.now() + timedelta(days=14),
            "created_by": "teacher_001",
            "published": True,
        },
        {
            "title": "机器学习模型训练实战",
            "description": "使用 Scikit-learn 构建一个简单的分类模型，并在真实数据集上进行训练和评估。",
            "difficulty": "高级",
            "tags": ["Machine Learning", "Scikit-learn", "AI"],
            "notebook_path": "course/ml-training.ipynb",
            "resources": {"cpu": 2.0, "memory": "4G", "storage": "2G"},
            "deadline": datetime.now() + timedelta(days=21),
            "created_by": "teacher_001",
            "published": True,
        },
        # --- Extra lab series used by the repo's bundled notebooks ---
        {
            "title": "实验四：NumPy 数组基础与运算",
            "description": "掌握 NumPy ndarray、索引切片、广播与基础运算，为后续数据分析与可视化打基础。",
            "difficulty": "初级",
            "tags": ["Data Science", "NumPy", "实验四"],
            "notebook_path": "course/numpy-lab4.ipynb",
            "resources": {"cpu": 1.0, "memory": "2G", "storage": "1G"},
            "deadline": datetime.now() + timedelta(days=10),
            "created_by": "teacher_001",
            "published": True,
        },
        {
            "title": "实验五：Matplotlib 数据可视化",
            "description": "学习使用 Matplotlib 进行折线图、柱状图、散点图等常用可视化方法。",
            "difficulty": "中级",
            "tags": ["Data Science", "Matplotlib", "实验五"],
            "notebook_path": "course/matplotlib-lab5.ipynb",
            "resources": {"cpu": 1.0, "memory": "2G", "storage": "1G"},
            "deadline": datetime.now() + timedelta(days=12),
            "created_by": "teacher_001",
            "published": True,
        },
        {
            "title": "实验七：Pandas 数据处理与分析",
            "description": "掌握 DataFrame 基础操作、数据清洗、分组聚合与可视化分析的常用流程。",
            "difficulty": "中级",
            "tags": ["Data Science", "Pandas", "实验七"],
            "notebook_path": "course/pandas-lab7.ipynb",
            "resources": {"cpu": 1.0, "memory": "2G", "storage": "1G"},
            "deadline": datetime.now() + timedelta(days=14),
            "created_by": "teacher_001",
            "published": True,
        },
        {
            "title": "综合实验：自动驾驶视觉入门",
            "description": "综合运用 Python、数据处理与计算机视觉基础，完成一个小型自动驾驶视觉实验。",
            "difficulty": "高级",
            "tags": ["Machine Learning", "CV", "综合实验"],
            "notebook_path": "course/autodrive-vision-lab8.ipynb",
            "resources": {"cpu": 2.0, "memory": "4G", "storage": "2G"},
            "deadline": datetime.now() + timedelta(days=21),
            "created_by": "teacher_001",
            "published": True,
        },
    ]

    created = False
    for seed in seeds:
        notebook_path = seed.get("notebook_path") or ""
        if _get_experiment_by_notebook_path(notebook_path) is not None:
            continue

        exp = Experiment(**seed)
        exp.id = str(uuid.uuid4())
        exp.created_at = datetime.now()
        experiments_db[exp.id] = exp
        created = True
        print(f"[seed] Created experiment: {exp.title} ({exp.notebook_path})")

    if created:
        _save_experiment_registry()

    return created


def _normalize_file_type(file_type: str) -> str:
    if not file_type:
        return ""
    return file_type.lower().strip().lstrip(".")


def _resource_preview_mode(record: ResourceFile) -> str:
    file_type = _normalize_file_type(record.file_type)
    if file_type == "pdf":
        return "pdf"
    if file_type in {"xls", "xlsx"}:
        return "sheet"
    if file_type in {"md", "markdown"}:
        return "markdown"
    if file_type in {"txt", "csv", "json", "py", "log"}:
        return "text"
    if file_type == "docx":
        return "docx"
    return "unsupported"


def _read_text_preview(file_path: str) -> str:
    content = None
    for encoding in ("utf-8-sig", "utf-8", "gbk"):
        try:
            with open(file_path, "r", encoding=encoding) as file_obj:
                content = file_obj.read(TEXT_PREVIEW_CHAR_LIMIT + 1)
            break
        except UnicodeDecodeError:
            continue
    if content is None:
        raise HTTPException(status_code=400, detail="文本文件编码无法识别")
    if len(content) > TEXT_PREVIEW_CHAR_LIMIT:
        return f"{content[:TEXT_PREVIEW_CHAR_LIMIT]}\n\n...（预览内容已截断）"
    return content


def _read_docx_preview(file_path: str) -> str:
    try:
        with zipfile.ZipFile(file_path, "r") as archive:
            xml_bytes = archive.read("word/document.xml")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Word 文档解析失败: {exc}") from exc

    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise HTTPException(status_code=400, detail=f"Word 文档内容损坏: {exc}") from exc

    namespace = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    lines = []
    for paragraph in root.findall(".//w:p", namespace):
        text_parts = [node.text for node in paragraph.findall(".//w:t", namespace) if node.text]
        if text_parts:
            lines.append("".join(text_parts))

    text = "\n".join(lines)
    if len(text) > TEXT_PREVIEW_CHAR_LIMIT:
        return f"{text[:TEXT_PREVIEW_CHAR_LIMIT]}\n\n...（预览内容已截断）"
    return text


def _resource_to_payload(record: ResourceFile, route_prefix: str = "/api/admin/resources") -> dict:
    normalized_prefix = route_prefix.rstrip("/")
    preview_mode = _resource_preview_mode(record)
    return {
        "id": record.id,
        "filename": record.filename,
        "file_type": record.file_type,
        "content_type": record.content_type,
        "size": record.size,
        "created_at": record.created_at,
        "created_by": record.created_by,
        "preview_mode": preview_mode,
        "previewable": preview_mode != "unsupported",
        "preview_url": f"{normalized_prefix}/{record.id}/preview",
        "download_url": f"{normalized_prefix}/{record.id}/download",
    }


def _get_resource_or_404(resource_id: str) -> ResourceFile:
    record = resource_files_db.get(resource_id)
    if not record:
        raise HTTPException(status_code=404, detail="资源文件不存在")
    return record


def _ensure_resource_file_exists(record: ResourceFile):
    if not os.path.exists(record.file_path):
        resource_files_db.pop(record.id, None)
        _save_resource_registry()
        raise HTTPException(status_code=404, detail="资源文件不存在")


def _list_resource_records(name_filter: str = "", type_filter: str = "") -> List[ResourceFile]:
    normalized_name_filter = (name_filter or "").strip().lower()
    normalized_type_filter = _normalize_file_type(type_filter or "")

    items = []
    for record in resource_files_db.values():
        if normalized_name_filter and normalized_name_filter not in record.filename.lower():
            continue
        if normalized_type_filter and _normalize_file_type(record.file_type) != normalized_type_filter:
            continue
        if not os.path.exists(record.file_path):
            continue
        items.append(record)

    items.sort(key=lambda item: item.created_at, reverse=True)
    return items


def _is_template_header(row_values: List[str]) -> bool:
    normalized = [_normalize_text(value) for value in row_values[:len(TEMPLATE_HEADERS)]]
    return (
        normalized[:len(TEMPLATE_HEADERS)] == TEMPLATE_HEADERS
        or normalized[:len(LEGACY_TEMPLATE_HEADERS)] == LEGACY_TEMPLATE_HEADERS
    )


def _read_rows_from_csv(file_content: bytes) -> List[Tuple[int, List[str]]]:
    try:
        content = file_content.decode("utf-8-sig")
    except UnicodeDecodeError:
        content = file_content.decode("gbk")

    parsed_rows: List[Tuple[int, List[str]]] = []
    column_count = len(TEMPLATE_HEADERS)
    reader = csv.reader(io.StringIO(content))
    for row_index, row in enumerate(reader, start=1):
        values = [_normalize_text(value) for value in row[:column_count]]
        while len(values) < column_count:
            values.append("")
        if row_index == 1 and _is_template_header(values):
            continue
        if not any(values):
            continue
        parsed_rows.append((row_index, values))
    return parsed_rows


def _read_rows_from_xlsx(file_content: bytes) -> List[Tuple[int, List[str]]]:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise HTTPException(status_code=500, detail="openpyxl is required for xlsx support") from exc

    parsed_rows: List[Tuple[int, List[str]]] = []
    column_count = len(TEMPLATE_HEADERS)
    workbook = load_workbook(io.BytesIO(file_content), read_only=True, data_only=True)
    sheet = workbook.active
    for row_index, row in enumerate(sheet.iter_rows(values_only=True), start=1):
        values = [_normalize_text(value) for value in list(row)[:column_count]]
        while len(values) < column_count:
            values.append("")
        if row_index == 1 and _is_template_header(values):
            continue
        if not any(values):
            continue
        parsed_rows.append((row_index, values))
    workbook.close()
    return parsed_rows


def _parse_student_import_rows(filename: str, file_content: bytes) -> List[Tuple[int, List[str]]]:
    extension = os.path.splitext((filename or "").lower())[1]
    if extension == ".csv":
        return _read_rows_from_csv(file_content)
    if extension == ".xlsx":
        return _read_rows_from_xlsx(file_content)
    raise HTTPException(status_code=400, detail="仅支持 .xlsx 或 .csv 文件")


def _build_csv_template() -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(TEMPLATE_HEADERS)
    return buffer.getvalue().encode("utf-8-sig")


def _build_xlsx_template() -> bytes:
    try:
        from openpyxl import Workbook
    except ImportError as exc:
        raise HTTPException(status_code=500, detail="openpyxl is required for xlsx support") from exc

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "students"
    sheet.append(TEMPLATE_HEADERS)
    output = io.BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def _is_class_template_header(row_values: List[str]) -> bool:
    normalized = [_normalize_text(value) for value in row_values[:len(CLASS_TEMPLATE_HEADERS)]]
    return normalized == CLASS_TEMPLATE_HEADERS


def _read_class_rows_from_csv(file_content: bytes) -> List[Tuple[int, List[str]]]:
    try:
        content = file_content.decode("utf-8-sig")
    except UnicodeDecodeError:
        content = file_content.decode("gbk")

    parsed_rows: List[Tuple[int, List[str]]] = []
    column_count = len(CLASS_TEMPLATE_HEADERS)
    reader = csv.reader(io.StringIO(content))
    for row_index, row in enumerate(reader, start=1):
        values = [_normalize_text(value) for value in row[:column_count]]
        while len(values) < column_count:
            values.append("")
        if row_index == 1 and _is_class_template_header(values):
            continue
        if not any(values):
            continue
        parsed_rows.append((row_index, values))
    return parsed_rows


def _read_class_rows_from_xlsx(file_content: bytes) -> List[Tuple[int, List[str]]]:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise HTTPException(status_code=500, detail="openpyxl is required for xlsx support") from exc

    parsed_rows: List[Tuple[int, List[str]]] = []
    column_count = len(CLASS_TEMPLATE_HEADERS)
    workbook = load_workbook(io.BytesIO(file_content), read_only=True, data_only=True)
    sheet = workbook.active
    for row_index, row in enumerate(sheet.iter_rows(values_only=True), start=1):
        values = [_normalize_text(value) for value in list(row)[:column_count]]
        while len(values) < column_count:
            values.append("")
        if row_index == 1 and _is_class_template_header(values):
            continue
        if not any(values):
            continue
        parsed_rows.append((row_index, values))
    workbook.close()
    return parsed_rows


def _parse_class_import_rows(filename: str, file_content: bytes) -> List[Tuple[int, List[str]]]:
    extension = os.path.splitext((filename or "").lower())[1]
    if extension == ".csv":
        return _read_class_rows_from_csv(file_content)
    if extension == ".xlsx":
        return _read_class_rows_from_xlsx(file_content)
    raise HTTPException(status_code=400, detail="仅支持 .xlsx 或 .csv 文件")


def _build_class_csv_template() -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(CLASS_TEMPLATE_HEADERS)
    return buffer.getvalue().encode("utf-8-sig")


def _build_class_xlsx_template() -> bytes:
    try:
        from openpyxl import Workbook
    except ImportError as exc:
        raise HTTPException(status_code=500, detail="openpyxl is required for xlsx support") from exc

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "classes"
    sheet.append(CLASS_TEMPLATE_HEADERS)
    output = io.BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def _get_submission_pdfs(student_exp_id: str) -> List[StudentSubmissionPDF]:
    items = [
        item for item in submission_pdfs_db.values()
        if item.student_exp_id == student_exp_id
    ]
    items.sort(key=lambda item: item.created_at, reverse=True)
    return items


def _pdf_status(item: StudentSubmissionPDF) -> str:
    if item.reviewed:
        return "已批阅"
    if item.viewed:
        return "已查看"
    return "未查看"


def _pdf_to_payload(item: StudentSubmissionPDF) -> dict:
    return {
        "id": item.id,
        "student_exp_id": item.student_exp_id,
        "experiment_id": item.experiment_id,
        "student_id": item.student_id,
        "filename": item.filename,
        "content_type": item.content_type,
        "size": item.size,
        "created_at": item.created_at,
        "download_url": f"/api/student-submissions/{item.id}/download",
        "viewed": item.viewed,
        "viewed_at": item.viewed_at,
        "viewed_by": item.viewed_by,
        "reviewed": item.reviewed,
        "reviewed_at": item.reviewed_at,
        "reviewed_by": item.reviewed_by,
        "review_status": _pdf_status(item),
        "annotations": [
            {
                "id": ann.id,
                "teacher_username": ann.teacher_username,
                "content": ann.content,
                "created_at": ann.created_at,
            }
            for ann in item.annotations
        ],
    }

# ==================== 初始化数据 ====================
@app.on_event("startup")
async def startup_event():
    """服务启动时初始化数据"""
    _load_user_registry()
    print(f"Loaded user registry: {len(classes_db)} classes, {len(students_db)} students")
    _load_resource_registry()
    print(f"Loaded resource registry: {len(resource_files_db)} files")
    _load_experiment_registry()
    print(f"Loaded experiment registry: {len(experiments_db)} experiments")
    _load_course_registry()
    print(f"Loaded course registry: {len(courses_db)} courses")
    _load_attachment_registry()
    print(f"Loaded attachment registry: {len(attachments_db)} attachments")
    _load_ai_shared_config()
    print("Loaded ai shared config")
    _sync_courses_from_experiments()

    # One-time seeding for this deployment. After seeding, allow teachers to delete/modify
    # experiments without them reappearing on restart.
    seed_version, seed_payload = _read_seed_marker()
    if seed_version == 0:
        _ensure_default_experiments()
        _ensure_default_attachments()
        try:
            _write_seed_marker(2, {"seeded_at": datetime.now().isoformat()})
        except OSError as exc:
            print(f"Failed to write seed marker: {exc}")
    elif seed_version == 1:
        # Migration: older seed logic could attach multiple Word variants. Clean it once.
        try:
            if _cleanup_seeded_attachments():
                print("[seed] Cleaned duplicate seeded attachments")
            _write_seed_marker(2, {"migrated_from": 1, "migrated_at": datetime.now().isoformat()})
        except OSError as exc:
            print(f"Failed to write seed marker: {exc}")

# ==================== API端点 ====================

@app.get("/")
def root():
    return {"message": "福州理工学院AI编程实践教学平台 API", "version": "1.0.0"}


@app.get("/api/health")
def api_health():
    return {
        "status": "ok",
        "service": "experiment-manager",
        "timestamp": datetime.now().isoformat(),
    }


@app.get("/metrics", response_class=PlainTextResponse)
def metrics():
    lines = [
        "# HELP training_backend_up Backend process up status (1=up).",
        "# TYPE training_backend_up gauge",
        "training_backend_up 1",
        "# HELP training_backend_students_total Total students loaded in memory.",
        "# TYPE training_backend_students_total gauge",
        f"training_backend_students_total {len(students_db)}",
        "# HELP training_backend_classes_total Total classes loaded in memory.",
        "# TYPE training_backend_classes_total gauge",
        f"training_backend_classes_total {len(classes_db)}",
        "# HELP training_backend_courses_total Total courses loaded in memory.",
        "# TYPE training_backend_courses_total gauge",
        f"training_backend_courses_total {len(courses_db)}",
        "# HELP training_backend_experiments_total Total experiments loaded in memory.",
        "# TYPE training_backend_experiments_total gauge",
        f"training_backend_experiments_total {len(experiments_db)}",
        "# HELP training_backend_attachments_total Total attachments loaded in memory.",
        "# TYPE training_backend_attachments_total gauge",
        f"training_backend_attachments_total {len(attachments_db)}",
        "# HELP training_backend_resources_total Total uploaded resources loaded in memory.",
        "# TYPE training_backend_resources_total gauge",
        f"training_backend_resources_total {len(resource_files_db)}",
    ]
    return "\n".join(lines) + "\n"

# ---------- 角色验证 ----------

@app.get("/api/check-role")
async def check_role(username: str):
    """检查用户角色"""
    return {
        "username": username,
        "role": "teacher" if is_teacher(username) else "student"
    }


@app.post("/api/auth/login")
async def login(payload: LoginRequest):
    """统一登录入口"""
    username = _normalize_text(payload.username)
    password = payload.password or ""
    if not username or not password:
        raise HTTPException(status_code=400, detail="用户名和密码不能为空")

    if is_teacher(username):
        if password != DEFAULT_PASSWORD:
            raise HTTPException(status_code=401, detail="用户名或密码错误")
        return {"username": username, "role": "teacher"}

    student = students_db.get(username)
    if not student:
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    if student.password_hash != _hash_password(password):
        raise HTTPException(status_code=401, detail="用户名或密码错误")

    return {
        "username": student.username,
        "role": student.role,
        "student_id": student.student_id,
        "real_name": student.real_name,
        "class_name": student.class_name,
        "organization": student.organization,
        "major": student.organization,
        "admission_year": _normalize_admission_year(student.admission_year),
    }


@app.get("/api/jupyterhub/auto-login-url")
async def get_jupyterhub_auto_login_url(username: str):
    """Return a tokenized JupyterLab URL so portal users don't need a second Hub login."""
    user = _normalize_text(username)
    if not user:
        raise HTTPException(status_code=400, detail="username不能为空")

    if not _jupyterhub_enabled():
        return {
            "jupyter_url": f"{JUPYTERHUB_PUBLIC_URL}/hub/home",
            "tokenized": False,
            "message": "JupyterHub token integration is disabled",
        }

    if not _ensure_user_server_running(user):
        raise HTTPException(status_code=503, detail="JupyterHub user server failed to start")

    token = _create_short_lived_user_token(user)
    if not token:
        # Fallback path: user may still have a valid Hub cookie from previous visits.
        return {
            "jupyter_url": _build_user_lab_url(user),
            "tokenized": False,
            "message": "Failed to mint user token, fell back to non-token URL",
        }

    return {
        "jupyter_url": _build_user_lab_url(user, token=token),
        "tokenized": True,
        "message": "ok",
    }


# ---------- 工作台：用户信息批量导入与管理 ----------

@app.get("/api/admin/classes", response_model=List[ClassRecord])
async def list_admin_classes(teacher_username: str):
    _ensure_teacher(teacher_username)
    return sorted(classes_db.values(), key=lambda item: item.name)


@app.get("/api/admin/classes/template")
async def download_class_template(teacher_username: str, format: str = "xlsx"):
    _ensure_teacher(teacher_username)
    template_format = format.lower()

    if template_format == "csv":
        payload = _build_class_csv_template()
        return StreamingResponse(
            io.BytesIO(payload),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": "attachment; filename=class_import_template.csv"},
        )

    if template_format == "xlsx":
        payload = _build_class_xlsx_template()
        return StreamingResponse(
            io.BytesIO(payload),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": "attachment; filename=class_import_template.xlsx"},
        )

    raise HTTPException(status_code=400, detail="format 必须是 xlsx 或 csv")


@app.post("/api/admin/classes/import")
async def import_admin_classes(teacher_username: str, file: UploadFile = File(...)):
    _ensure_teacher(teacher_username)
    if not file.filename:
        raise HTTPException(status_code=400, detail="文件名不能为空")

    file_content = await file.read()
    parsed_rows = _parse_class_import_rows(file.filename, file_content)
    now = datetime.now()

    existing_class_names = {item.name for item in classes_db.values()}
    file_class_names = set()
    success_classes: List[ClassRecord] = []
    errors = []
    skipped_count = 0

    for row_number, row in parsed_rows:
        admission_year_raw, major_name, class_name = row
        normalized_year = _normalize_admission_year(admission_year_raw)
        normalized_major = _normalize_text(major_name)
        normalized_class = _normalize_text(class_name)

        if not all([normalized_year, normalized_major, normalized_class]):
            errors.append({"row": row_number, "reason": "入学年级、专业、班级不能为空"})
            continue

        merged_class_name = _build_class_name(normalized_year, normalized_major, normalized_class)
        if not merged_class_name:
            errors.append({"row": row_number, "reason": "班级名称格式无效"})
            continue

        if merged_class_name in existing_class_names:
            skipped_count += 1
            errors.append({"row": row_number, "reason": f"班级重复（系统中已存在）: {merged_class_name}"})
            continue

        if merged_class_name in file_class_names:
            skipped_count += 1
            errors.append({"row": row_number, "reason": f"班级重复（文件内）: {merged_class_name}"})
            continue

        file_class_names.add(merged_class_name)
        success_classes.append(
            ClassRecord(
                id=str(uuid.uuid4()),
                name=merged_class_name,
                created_by=teacher_username,
                created_at=now,
            )
        )

    for record in success_classes:
        classes_db[record.id] = record

    if success_classes:
        _save_user_registry()

    failed_count = len(errors) - skipped_count
    return {
        "total_rows": len(parsed_rows),
        "success_count": len(success_classes),
        "skipped_count": skipped_count,
        "failed_count": failed_count,
        "errors": errors,
    }


@app.post("/api/admin/classes", response_model=ClassRecord)
async def create_admin_class(payload: ClassCreateRequest):
    _ensure_teacher(payload.teacher_username)
    class_name = _normalize_text(payload.name)
    if not class_name:
        raise HTTPException(status_code=400, detail="班级名称不能为空")
    if any(item.name == class_name for item in classes_db.values()):
        raise HTTPException(status_code=400, detail="班级已存在")

    record = ClassRecord(
        id=str(uuid.uuid4()),
        name=class_name,
        created_by=payload.teacher_username,
        created_at=datetime.now(),
    )
    classes_db[record.id] = record
    _save_user_registry()
    return record


@app.delete("/api/admin/classes/{class_id}")
async def delete_admin_class(class_id: str, teacher_username: str):
    _ensure_teacher(teacher_username)
    if class_id not in classes_db:
        raise HTTPException(status_code=404, detail="班级不存在")

    class_name = classes_db[class_id].name
    if any(item.class_name == class_name for item in students_db.values()):
        raise HTTPException(status_code=409, detail="班级已被学生使用，无法删除")

    del classes_db[class_id]
    _save_user_registry()
    return {"message": "班级已删除"}


@app.get("/api/admin/students/template")
async def download_student_template(teacher_username: str, format: str = "xlsx"):
    _ensure_teacher(teacher_username)
    template_format = format.lower()

    if template_format == "csv":
        payload = _build_csv_template()
        return StreamingResponse(
            io.BytesIO(payload),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": "attachment; filename=student_import_template.csv"},
        )

    if template_format == "xlsx":
        payload = _build_xlsx_template()
        return StreamingResponse(
            io.BytesIO(payload),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": "attachment; filename=student_import_template.xlsx"},
        )

    raise HTTPException(status_code=400, detail="format 必须是 xlsx 或 csv")


@app.post("/api/admin/students/import")
async def import_students(teacher_username: str, file: UploadFile = File(...)):
    _ensure_teacher(teacher_username)
    if not file.filename:
        raise HTTPException(status_code=400, detail="文件名不能为空")

    file_content = await file.read()
    parsed_rows = _parse_student_import_rows(file.filename, file_content)

    class_names = {item.name for item in classes_db.values()}
    existing_student_ids = set(students_db.keys())
    file_student_ids = set()
    now = datetime.now()

    success_students: List[StudentRecord] = []
    errors = []
    skipped_count = 0

    for row_number, row in parsed_rows:
        student_id, real_name, class_name, organization, phone, admission_year_raw = row
        admission_year = _normalize_admission_year(admission_year_raw) or _infer_admission_year(student_id)
        if not all([student_id, real_name, class_name, organization, phone]):
            errors.append({"row": row_number, "student_id": student_id, "reason": "字段不能为空"})
            continue
        if not admission_year:
            errors.append({"row": row_number, "student_id": student_id, "reason": "入学年级无效"})
            continue
        if student_id in TEACHER_ACCOUNTS:
            errors.append({"row": row_number, "student_id": student_id, "reason": "学号不能与教师账号冲突"})
            continue
        if class_name not in class_names:
            errors.append({"row": row_number, "student_id": student_id, "reason": "班级不存在"})
            continue
        if student_id in existing_student_ids:
            skipped_count += 1
            errors.append({"row": row_number, "student_id": student_id, "reason": "学号重复（系统中已存在）"})
            continue
        if student_id in file_student_ids:
            skipped_count += 1
            errors.append({"row": row_number, "student_id": student_id, "reason": "学号重复（文件内）"})
            continue

        file_student_ids.add(student_id)
        success_students.append(
            StudentRecord(
                student_id=student_id,
                username=student_id,
                real_name=real_name,
                class_name=class_name,
                admission_year=admission_year,
                organization=organization,
                phone=phone,
                role="student",
                password_hash=_hash_password(DEFAULT_PASSWORD),
                created_at=now,
                updated_at=now,
            )
        )

    for item in success_students:
        students_db[item.student_id] = item

    if success_students:
        _save_user_registry()

    failed_count = len(errors) - skipped_count
    return {
        "total_rows": len(parsed_rows),
        "success_count": len(success_students),
        "skipped_count": skipped_count,
        "failed_count": failed_count,
        "errors": errors,
    }


@app.get("/api/admin/students")
async def list_admin_students(
    teacher_username: str,
    keyword: str = "",
    class_name: str = "",
    admission_year: str = "",
    page: int = 1,
    page_size: int = 20,
):
    _ensure_teacher(teacher_username)
    page = max(page, 1)
    page_size = max(1, min(page_size, 100))

    normalized_keyword = _normalize_text(keyword).lower()
    normalized_class_name = _normalize_text(class_name)
    normalized_admission_year = _normalize_admission_year(admission_year)
    students = list(students_db.values())

    if normalized_keyword:
        students = [
            item for item in students
            if normalized_keyword in item.student_id.lower() or normalized_keyword in item.real_name.lower()
        ]

    if normalized_class_name:
        students = [item for item in students if item.class_name == normalized_class_name]
    if normalized_admission_year:
        students = [
            item for item in students
            if _normalize_admission_year(item.admission_year) == normalized_admission_year
        ]

    students.sort(key=lambda item: item.created_at, reverse=True)
    total = len(students)
    start = (page - 1) * page_size
    end = start + page_size
    paged_students = students[start:end]

    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": [
            {
                "student_id": item.student_id,
                "username": item.username,
                "real_name": item.real_name,
                "class_name": item.class_name,
                "admission_year": _normalize_admission_year(item.admission_year),
                "admission_year_label": _format_admission_year_label(item.admission_year),
                "organization": item.organization,
                "phone": item.phone,
                "role": item.role,
                "created_at": item.created_at,
                "updated_at": item.updated_at,
            }
            for item in paged_students
        ],
    }


@app.get("/api/admin/students/admission-years")
async def list_admission_year_options(teacher_username: str):
    _ensure_teacher(teacher_username)
    year_set = {year for year in DEFAULT_ADMISSION_YEAR_OPTIONS}
    year_set.update(
        _normalize_admission_year(item.admission_year)
        for item in students_db.values()
        if _normalize_admission_year(item.admission_year)
    )
    years = sorted(year_set)
    return [{"value": year, "label": f"{year}级"} for year in years]


@app.post("/api/admin/students/{student_id}/reset-password")
async def reset_student_password(student_id: str, teacher_username: str):
    _ensure_teacher(teacher_username)
    if student_id not in students_db:
        raise HTTPException(status_code=404, detail="学生不存在")

    student = students_db[student_id]
    student.password_hash = _hash_password(DEFAULT_PASSWORD)
    student.updated_at = datetime.now()
    _save_user_registry()
    return {"message": "密码已重置", "student_id": student_id}


@app.delete("/api/admin/students/{student_id}")
async def delete_student(student_id: str, teacher_username: str):
    _ensure_teacher(teacher_username)
    if student_id not in students_db:
        raise HTTPException(status_code=404, detail="学生不存在")

    del students_db[student_id]
    _save_user_registry()
    return {"message": "学生已删除", "student_id": student_id}

# ---------- 实验管理 ----------

@app.post("/api/experiments", response_model=Experiment)
async def create_experiment(experiment: Experiment):
    """创建新实验"""
    normalized_teacher = _normalize_text(experiment.created_by)
    _ensure_teacher(normalized_teacher)
    experiment.created_by = normalized_teacher

    course_record, _ = _resolve_or_create_teacher_course(
        normalized_teacher,
        _resolve_course_name(experiment),
        experiment.course_id,
    )

    experiment.id = str(uuid.uuid4())
    experiment.created_at = datetime.now()
    experiment.course_id = course_record.id
    experiment.course_name = course_record.name
    experiments_db[experiment.id] = experiment

    course_record.updated_at = experiment.created_at
    _save_course_registry()
    _save_experiment_registry()
    return experiment

@app.get("/api/experiments", response_model=List[Experiment])
async def list_experiments(
    difficulty: Optional[DifficultyLevel] = None,
    tag: Optional[str] = None,
    username: Optional[str] = None
):
    """获取实验列表（支持筛选）"""
    experiments = list (experiments_db.values())
    
    # 学生只能看到已发布的实验
    if username and not is_teacher(username):
        experiments = [e for e in experiments if e.published]
    
    if difficulty:
        experiments = [e for e in experiments if e.difficulty == difficulty]
    
    if tag:
        experiments = [e for e in experiments if tag in e.tags]
    
    return experiments

@app.get("/api/experiments/{experiment_id}", response_model=Experiment)
async def get_experiment(experiment_id: str):
    """获取实验详情"""
    if experiment_id not in experiments_db:
        raise HTTPException(status_code=404, detail="实验不存在")
    return experiments_db[experiment_id]

@app.put("/api/experiments/{experiment_id}", response_model=Experiment)
async def update_experiment(experiment_id: str, experiment: Experiment):
    """更新实验"""
    if experiment_id not in experiments_db:
        raise HTTPException(status_code=404, detail="实验不存在")

    existing = experiments_db[experiment_id]
    experiment.id = experiment_id
    if experiment.created_at is None:
        experiment.created_at = existing.created_at
    if not experiment.created_by:
        experiment.created_by = existing.created_by

    normalized_teacher = _normalize_text(experiment.created_by)
    _ensure_teacher(normalized_teacher)
    experiment.created_by = normalized_teacher

    requested_course_id = experiment.course_id or existing.course_id
    requested_course_name = _resolve_course_name(experiment)
    if not _normalize_text(experiment.course_name):
        requested_course_name = _resolve_course_name(existing)

    course_record, _ = _resolve_or_create_teacher_course(
        normalized_teacher,
        requested_course_name,
        requested_course_id,
    )

    experiment.course_id = course_record.id
    experiment.course_name = course_record.name
    experiments_db[experiment_id] = experiment
    course_record.updated_at = datetime.now()
    _save_course_registry()
    _save_experiment_registry()
    return experiment

@app.delete("/api/experiments/{experiment_id}")
async def delete_experiment(experiment_id: str):
    """删除实验"""
    if experiment_id not in experiments_db:
        raise HTTPException(status_code=404, detail="实验不存在")

    removed_attachment_ids = [
        att_id
        for att_id, item in attachments_db.items()
        if item.experiment_id == experiment_id
    ]
    for att_id in removed_attachment_ids:
        item = attachments_db.pop(att_id, None)
        if item and os.path.exists(item.file_path):
            try:
                os.remove(item.file_path)
            except OSError:
                pass
    if removed_attachment_ids:
        _save_attachment_registry()

    removed_exp = experiments_db.pop(experiment_id)
    course_id = _normalize_text(removed_exp.course_id)
    if course_id and course_id in courses_db:
        courses_db[course_id].updated_at = datetime.now()
        _save_course_registry()

    _save_experiment_registry()
    return {"message": "实验已删除"}

# ---------- 学生实验管理 ----------

@app.post("/api/student-experiments/start/{experiment_id}")
async def start_experiment(experiment_id: str, student_id: str):
    """学生开始实验 (JupyterHub 多租户)"""
    if experiment_id not in experiments_db:
        raise HTTPException(status_code=404, detail="实验不存在")

    student_id = _normalize_text(student_id)
    if not student_id:
        raise HTTPException(status_code=400, detail="student_id不能为空")

    experiment = experiments_db[experiment_id]
    user_notebook_name = f"{student_id}_{experiment_id[:8]}.ipynb"
    notebook_relpath = f"work/{user_notebook_name}"

    existing_records = [
        exp for exp in student_experiments_db.values()
        if exp.student_id == student_id and exp.experiment_id == experiment_id
    ]
    student_exp = max(
        existing_records,
        key=lambda item: item.start_time or datetime.min
    ) if existing_records else None

    if student_exp is None:
        student_exp = StudentExperiment(
            id=str(uuid.uuid4()),
            experiment_id=experiment_id,
            student_id=student_id,
            status=ExperimentStatus.IN_PROGRESS,
            start_time=datetime.now(),
            notebook_content=user_notebook_name  # Store the filename for later reference
        )
        student_experiments_db[student_exp.id] = student_exp

    # Best-effort: spawn server and copy template into user's work dir.
    user_token_for_url = None
    if _jupyterhub_enabled():
        try:
            if _ensure_user_server_running(student_id):
                user_token = _create_short_lived_user_token(student_id)
                if user_token:
                    user_token_for_url = user_token
                    # Ensure work directory exists in the user's server.
                    dir_resp = _user_contents_request(student_id, user_token, "GET", "work", params={"content": 0})
                    if dir_resp.status_code == 404:
                        _user_contents_request(student_id, user_token, "PUT", "work", json={"type": "directory"})

                    exists_resp = _user_contents_request(
                        student_id, user_token, "GET", notebook_relpath, params={"content": 0}
                    )
                    if exists_resp.status_code == 404:
                        notebook_json = None
                        template_path = _normalize_text(experiment.notebook_path or "")
                        if template_path:
                            tpl_resp = _user_contents_request(
                                student_id, user_token, "GET", template_path, params={"content": 1}
                            )
                            if tpl_resp.status_code == 200:
                                tpl_payload = tpl_resp.json() or {}
                                if tpl_payload.get("type") == "notebook" and tpl_payload.get("content"):
                                    notebook_json = tpl_payload.get("content")

                        if notebook_json is None:
                            notebook_json = _empty_notebook_json()

                        put_resp = _user_contents_request(
                            student_id,
                            user_token,
                            "PUT",
                            notebook_relpath,
                            json={"type": "notebook", "format": "json", "content": notebook_json},
                        )
                        if put_resp.status_code not in {200, 201}:
                            print(
                                f"Failed to create notebook via Jupyter API ({put_resp.status_code}): {put_resp.text[:200]}"
                            )
        except Exception as exc:
            print(f"JupyterHub integration error: {exc}")

    jupyter_url = _build_user_lab_url(student_id, path=notebook_relpath, token=user_token_for_url)
    return {
        "student_experiment_id": student_exp.id,
        "jupyter_url": jupyter_url,
        "message": "实验环境已启动"
    }

@app.post("/api/student-experiments/{student_exp_id}/submit")
async def submit_experiment(
    student_exp_id: str,
    submission: SubmitExperimentRequest
):
    """提交实验"""
    if student_exp_id not in student_experiments_db:
        raise HTTPException(status_code=404, detail="学生实验记录不存在")
    
    student_exp = student_experiments_db[student_exp_id]

    # Primary strategy (multi-tenant): read notebook from the student's JupyterHub server.
    # Fallback: accept payload.notebook_content if provided.
    try:
        if _jupyterhub_enabled():
            student_id = _normalize_text(student_exp.student_id)
            if not student_id:
                raise ValueError("student_id missing")

            if not _ensure_user_server_running(student_id):
                raise RuntimeError("JupyterHub server not running")

            user_token = _create_short_lived_user_token(student_id)
            if not user_token:
                raise RuntimeError("Failed to create user API token")

            def _parse_iso(value) -> datetime:
                if not value:
                    return datetime.min
                if isinstance(value, str):
                    text = value.replace("Z", "+00:00")
                    try:
                        return datetime.fromisoformat(text)
                    except ValueError:
                        return datetime.min
                return datetime.min

            target_path = ""
            list_resp = _user_contents_request(student_id, user_token, "GET", "work", params={"content": 1})
            if list_resp.status_code == 200:
                listing = list_resp.json() or {}
                entries = listing.get("content") if isinstance(listing, dict) else None
                if isinstance(entries, list):
                    notebook_entries = []
                    for entry in entries:
                        if not isinstance(entry, dict):
                            continue
                        name = (entry.get("name") or "").lower()
                        etype = entry.get("type") or ""
                        if etype == "notebook" or name.endswith(".ipynb"):
                            notebook_entries.append(
                                (
                                    _parse_iso(entry.get("last_modified") or entry.get("created")),
                                    entry.get("path") or "",
                                )
                            )
                    notebook_entries.sort(key=lambda item: item[0], reverse=True)
                    if notebook_entries and notebook_entries[0][1]:
                        target_path = notebook_entries[0][1]

            if not target_path:
                assigned_name = f"{student_id}_{student_exp.experiment_id[:8]}.ipynb"
                target_path = f"work/{assigned_name}"

            file_resp = _user_contents_request(student_id, user_token, "GET", target_path, params={"content": 1})
            if file_resp.status_code != 200:
                raise RuntimeError(f"Failed to read notebook ({file_resp.status_code})")

            file_payload = file_resp.json() or {}
            notebook_content = file_payload.get("content")
            if isinstance(notebook_content, dict):
                student_exp.notebook_content = json.dumps(notebook_content, ensure_ascii=False)
            else:
                student_exp.notebook_content = json.dumps(file_payload, ensure_ascii=False)
        elif submission and submission.notebook_content:
            student_exp.notebook_content = submission.notebook_content
        else:
            student_exp.notebook_content = "Error: JupyterHub not configured, and no notebook content provided"
    except Exception as e:
        student_exp.notebook_content = f"Error reading notebook: {str(e)}"
        print(f"Error reading notebook: {e}")

    student_exp.status = ExperimentStatus.SUBMITTED
    student_exp.submit_time = datetime.now()
    
    return {
        "message": "实验已提交",
        "submit_time": student_exp.submit_time
    }


@app.post("/api/student-experiments/{student_exp_id}/pdf")
async def upload_submission_pdf(student_exp_id: str, file: UploadFile = File(...)):
    """学生上传提交PDF"""
    if student_exp_id not in student_experiments_db:
        raise HTTPException(status_code=404, detail="学生实验记录不存在")
    if not file.filename:
        raise HTTPException(status_code=400, detail="文件名不能为空")

    is_pdf = (
        file.filename.lower().endswith(".pdf")
        or (file.content_type or "").lower() == "application/pdf"
    )
    if not is_pdf:
        raise HTTPException(status_code=400, detail="仅支持 PDF 文件")

    student_exp = student_experiments_db[student_exp_id]
    submission_pdf_id = str(uuid.uuid4())
    safe_filename = file.filename.replace(" ", "_")
    file_path = os.path.join(UPLOAD_DIR, f"submission_{submission_pdf_id}_{safe_filename}")

    try:
        with open(file_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"保存PDF失败: {exc}") from exc

    file_size = os.path.getsize(file_path)
    if file_size <= 0:
        if os.path.exists(file_path):
            os.remove(file_path)
        raise HTTPException(status_code=400, detail="PDF文件为空")

    record = StudentSubmissionPDF(
        id=submission_pdf_id,
        student_exp_id=student_exp_id,
        experiment_id=student_exp.experiment_id,
        student_id=student_exp.student_id,
        filename=file.filename,
        file_path=file_path,
        content_type="application/pdf",
        size=file_size,
        created_at=datetime.now(),
    )
    submission_pdfs_db[submission_pdf_id] = record

    return {
        "id": record.id,
        "student_exp_id": record.student_exp_id,
        "filename": record.filename,
        "size": record.size,
        "created_at": record.created_at,
        "review_status": _pdf_status(record),
        "download_url": f"/api/student-submissions/{record.id}/download",
    }


@app.get("/api/student-experiments/{student_exp_id}/pdfs")
async def list_submission_pdfs(student_exp_id: str):
    """获取某次学生提交关联的PDF文件"""
    if student_exp_id not in student_experiments_db:
        raise HTTPException(status_code=404, detail="学生实验记录不存在")

    return [_pdf_to_payload(item) for item in _get_submission_pdfs(student_exp_id)]


@app.post("/api/student-submissions/{pdf_id}/view")
async def mark_submission_pdf_viewed(pdf_id: str, teacher_username: str):
    """教师标记PDF已查看"""
    _ensure_teacher(teacher_username)
    if pdf_id not in submission_pdfs_db:
        raise HTTPException(status_code=404, detail="提交PDF不存在")

    item = submission_pdfs_db[pdf_id]
    item.viewed = True
    item.viewed_at = datetime.now()
    item.viewed_by = teacher_username
    return _pdf_to_payload(item)


@app.post("/api/student-submissions/{pdf_id}/annotations")
async def add_submission_pdf_annotation(pdf_id: str, payload: PDFAnnotationCreateRequest):
    """教师对PDF添加批注"""
    _ensure_teacher(payload.teacher_username)
    if pdf_id not in submission_pdfs_db:
        raise HTTPException(status_code=404, detail="提交PDF不存在")

    content = _normalize_text(payload.content)
    if not content:
        raise HTTPException(status_code=400, detail="批注内容不能为空")

    item = submission_pdfs_db[pdf_id]
    if not item.viewed:
        item.viewed = True
        item.viewed_at = datetime.now()
        item.viewed_by = payload.teacher_username

    annotation = PDFAnnotation(
        id=str(uuid.uuid4()),
        teacher_username=payload.teacher_username,
        content=content,
        created_at=datetime.now(),
    )
    item.annotations.append(annotation)
    return _pdf_to_payload(item)

@app.get("/api/student-experiments/my-experiments/{student_id}")
async def get_student_experiments(student_id: str):
    """获取学生的所有实验"""
    student_exps = [
        exp for exp in student_experiments_db.values()
        if exp.student_id == student_id
    ]
    return student_exps

@app.get("/api/student-experiments/{student_exp_id}")
async def get_student_experiment_detail(student_exp_id: str):
    """获取学生实验详情"""
    if student_exp_id not in student_experiments_db:
        raise HTTPException(status_code=404, detail="学生实验记录不存在")
    return student_experiments_db[student_exp_id]

@app.get("/api/student/courses-with-status")
async def get_student_courses_with_status(student_id: str):
    """获取学生的课程列表及完成状态"""
    # 获取所有已发布的课程
    published_courses = [
        exp for exp in experiments_db.values()
        if exp.published
    ]
    
    # 获取该学生的所有实验记录
    student_records = {
        exp.experiment_id: exp
        for exp in student_experiments_db.values()
        if exp.student_id == student_id
    }
    
    # 组合数据
    courses_with_status = []
    for course in published_courses:
        record = student_records.get(course.id)
        courses_with_status.append({
            "course": course,
            "status": record.status.value if record else "未开始",
            "start_time": record.start_time if record else None,
            "submit_time": record.submit_time if record else None,
            "score": record.score if record else None,
            "student_exp_id": record.id if record else None
        })
    
    return courses_with_status


@app.get("/api/student/profile")
async def get_student_profile(student_id: str):
    """Get student profile for student-side header display."""
    student = students_db.get(student_id)
    if not student:
        raise HTTPException(status_code=404, detail="学生不存在")
    return {
        "student_id": student.student_id,
        "real_name": student.real_name,
        "class_name": student.class_name,
        "organization": student.organization,
        "major": student.organization,
        "admission_year": _normalize_admission_year(student.admission_year),
        "admission_year_label": _format_admission_year_label(student.admission_year),
    }


@app.post("/api/student/profile/change-password")
async def change_student_password(payload: StudentPasswordChangeRequest):
    student_id = _normalize_text(payload.student_id)
    old_password = payload.old_password or ""
    new_password = payload.new_password or ""

    if not student_id or not old_password or not new_password:
        raise HTTPException(status_code=400, detail="学号、旧密码和新密码不能为空")

    student = students_db.get(student_id)
    if not student:
        raise HTTPException(status_code=404, detail="学生不存在")

    if student.password_hash != _hash_password(old_password):
        raise HTTPException(status_code=401, detail="旧密码错误")

    if len(new_password) < 6:
        raise HTTPException(status_code=400, detail="新密码长度不能少于6位")

    if old_password == new_password:
        raise HTTPException(status_code=400, detail="新密码不能与旧密码相同")

    student.password_hash = _hash_password(new_password)
    student.updated_at = datetime.now()
    _save_user_registry()

    return {"message": "密码修改成功"}

# ---------- 教师功能 ----------

@app.get("/api/teacher/experiments/{experiment_id}/submissions")
async def get_experiment_submissions(experiment_id: str):
    """教师查看某个实验的所有提交"""
    submissions = []
    for exp in student_experiments_db.values():
        if exp.experiment_id != experiment_id:
            continue
        payload = exp.dict()
        pdf_items = _get_submission_pdfs(exp.id)
        payload["pdf_attachments"] = [
            _pdf_to_payload(item)
            for item in pdf_items
        ]
        payload["pdf_count"] = len(pdf_items)
        submissions.append(payload)

    return submissions

@app.post("/api/teacher/grade/{student_exp_id}")
async def grade_experiment(
    student_exp_id: str,
    score: float,
    comment: Optional[str] = None,
    teacher_username: Optional[str] = None
):
    """教师评分"""
    if student_exp_id not in student_experiments_db:
        raise HTTPException(status_code=404, detail="学生实验记录不存在")
    
    if not (0 <= score <= 100):
        raise HTTPException(status_code=400, detail="分数必须在0-100之间")
    
    student_exp = student_experiments_db[student_exp_id]
    student_exp.score = score
    student_exp.teacher_comment = comment
    student_exp.status = ExperimentStatus.GRADED

    reviewer = teacher_username if teacher_username and is_teacher(teacher_username) else "teacher"
    now = datetime.now()
    for item in submission_pdfs_db.values():
        if item.student_exp_id != student_exp_id:
            continue
        item.reviewed = True
        item.reviewed_at = now
        item.reviewed_by = reviewer
        if not item.viewed:
            item.viewed = True
            item.viewed_at = now
            item.viewed_by = reviewer
    
    return {
        "message": "评分成功",
        "score": score
    }

# ---------- 教师课程管理 ----------

def _course_to_payload(course: CourseRecord) -> dict:
    experiments = sorted(
        _list_course_experiments(course),
        key=lambda item: item.created_at or datetime.min,
        reverse=True,
    )
    published_count = sum(1 for item in experiments if item.published)
    latest_experiment_at = experiments[0].created_at if experiments else None
    tags = sorted(
        {
            tag
            for item in experiments
            for tag in (item.tags or [])
            if _normalize_text(tag)
        }
    )
    return {
        "id": course.id,
        "name": course.name,
        "description": course.description or "",
        "created_by": course.created_by,
        "created_at": course.created_at,
        "updated_at": course.updated_at,
        "experiment_count": len(experiments),
        "published_count": published_count,
        "latest_experiment_at": latest_experiment_at,
        "tags": tags,
        "experiments": experiments,
    }


@app.get("/api/teacher/courses")
async def get_teacher_courses(teacher_username: str):
    """Return course list for the current teacher with nested experiments."""
    normalized_teacher = _normalize_text(teacher_username)
    _ensure_teacher(normalized_teacher)

    course_items = [
        item
        for item in courses_db.values()
        if _normalize_text(item.created_by) == normalized_teacher
    ]
    course_items.sort(
        key=lambda item: item.updated_at or item.created_at or datetime.min,
        reverse=True,
    )
    return [_course_to_payload(item) for item in course_items]


@app.post("/api/teacher/courses")
async def create_teacher_course(payload: CourseCreateRequest):
    normalized_teacher = _normalize_text(payload.teacher_username)
    _ensure_teacher(normalized_teacher)

    course_name = _normalize_text(payload.name)
    if not course_name:
        raise HTTPException(status_code=400, detail="课程名称不能为空")

    if _find_teacher_course_by_name(normalized_teacher, course_name):
        raise HTTPException(status_code=409, detail="课程名称已存在")

    course = _create_course_record(course_name, normalized_teacher, payload.description or "")
    _save_course_registry()
    return _course_to_payload(course)


@app.patch("/api/teacher/courses/{course_id}")
async def update_teacher_course(course_id: str, payload: CourseUpdateRequest):
    normalized_teacher = _normalize_text(payload.teacher_username)
    _ensure_teacher(normalized_teacher)

    course = courses_db.get(course_id)
    if not course or _normalize_text(course.created_by) != normalized_teacher:
        raise HTTPException(status_code=404, detail="课程不存在")

    next_name = _normalize_text(payload.name) or course.name
    if _normalize_text(next_name).lower() != _normalize_text(course.name).lower():
        if _find_teacher_course_by_name(normalized_teacher, next_name):
            raise HTTPException(status_code=409, detail="课程名称已存在")
        old_name = course.name
        course.name = next_name
        # Keep experiment grouping一致：课程改名后同步改实验中的 course_name
        for exp in experiments_db.values():
            if _normalize_text(exp.course_id) != _normalize_text(course.id):
                continue
            if _normalize_text(exp.created_by) != normalized_teacher:
                continue
            if _normalize_text(exp.course_name) == _normalize_text(old_name):
                exp.course_name = next_name
        _save_experiment_registry()

    if payload.description is not None:
        course.description = _normalize_text(payload.description)
    course.updated_at = datetime.now()
    _save_course_registry()
    return _course_to_payload(course)


@app.delete("/api/teacher/courses/{course_id}")
async def delete_teacher_course(course_id: str, teacher_username: str, delete_experiments: bool = False):
    normalized_teacher = _normalize_text(teacher_username)
    _ensure_teacher(normalized_teacher)

    course = courses_db.get(course_id)
    if not course or _normalize_text(course.created_by) != normalized_teacher:
        raise HTTPException(status_code=404, detail="课程不存在")

    related_experiments = _list_course_experiments(course)
    if related_experiments and not delete_experiments:
        raise HTTPException(status_code=409, detail="课程下存在实验，请先删除实验或传入 delete_experiments=true")

    if delete_experiments:
        removed_attachment_ids = []
        for item in related_experiments:
            experiments_db.pop(item.id, None)
            removed_attachment_ids.extend(
                att_id
                for att_id, att in attachments_db.items()
                if att.experiment_id == item.id
            )

        for att_id in removed_attachment_ids:
            att = attachments_db.pop(att_id, None)
            if att and os.path.exists(att.file_path):
                try:
                    os.remove(att.file_path)
                except OSError:
                    pass

        if removed_attachment_ids:
            _save_attachment_registry()

        _save_experiment_registry()

    courses_db.pop(course_id, None)
    _save_course_registry()
    return {"message": "课程已删除", "id": course_id}


@app.patch("/api/teacher/courses/{course_id}/publish")
async def toggle_course_publish(course_id: str, teacher_username: str, published: bool):
    """发布/取消发布课程"""
    normalized_teacher = _normalize_text(teacher_username)
    _ensure_teacher(normalized_teacher)

    course = courses_db.get(course_id)
    if not course or _normalize_text(course.created_by) != normalized_teacher:
        raise HTTPException(status_code=404, detail="课程不存在")

    related_experiments = _list_course_experiments(course)
    if not related_experiments:
        return {
            "message": "课程下暂无实验",
            "published": published,
            "updated": 0,
        }

    for item in related_experiments:
        item.published = published

    course.updated_at = datetime.now()
    _save_experiment_registry()
    _save_course_registry()
    return {
        "message": f"课程已{'发布' if published else '取消发布'}",
        "published": published,
        "updated": len(related_experiments),
    }


@app.get("/api/teacher/progress")
async def get_all_student_progress(teacher_username: str):
    """Only include progress records for courses created by current teacher."""
    normalized_teacher = _normalize_text(teacher_username)
    _ensure_teacher(normalized_teacher)
    owned_course_ids = {
        item.id
        for item in experiments_db.values()
        if _normalize_text(item.created_by) == normalized_teacher
    }

    progress = [
        {
            "student_id": exp.student_id,
            "experiment_id": exp.experiment_id,
            "status": exp.status.value,
            "start_time": exp.start_time,
            "submit_time": exp.submit_time,
            "score": exp.score
        }
        for exp in student_experiments_db.values()
        if exp.experiment_id in owned_course_ids
    ]

    return progress


@app.get("/api/teacher/statistics")
async def get_statistics():
    """获取统计数据"""
    total_experiments = len(experiments_db)
    total_submissions = len(student_experiments_db)
    
    status_count = {}
    for exp in student_experiments_db.values():
        status_count[exp.status.value] = status_count.get(exp.status.value, 0) + 1
    
    return {
        "total_experiments": total_experiments,
        "total_submissions": total_submissions,
        "status_distribution": status_count
    }

# ==================== 附件管理 ====================

class Attachment(BaseModel):
    id: str
    experiment_id: str
    filename: str
    file_path: str
    content_type: str
    size: int
    created_at: datetime

attachments_db = {}


def _attachment_to_dict(record: Attachment) -> dict:
    return jsonable_encoder(record)


def _save_attachment_registry():
    payload = {
        "items": [
            _attachment_to_dict(item)
            for item in attachments_db.values()
            if os.path.exists(item.file_path)
        ],
    }
    tmp_path = f"{ATTACHMENT_REGISTRY_FILE}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as file_obj:
        json.dump(payload, file_obj, ensure_ascii=False, indent=2)
    os.replace(tmp_path, ATTACHMENT_REGISTRY_FILE)


def _load_attachment_registry():
    attachments_db.clear()
    if not os.path.exists(ATTACHMENT_REGISTRY_FILE):
        return

    try:
        with open(ATTACHMENT_REGISTRY_FILE, "r", encoding="utf-8") as file_obj:
            payload = json.load(file_obj)
    except Exception as exc:
        print(f"Failed to load attachment registry: {exc}")
        return

    for item in payload.get("items", []):
        try:
            record = Attachment(**item)
            if record.id and os.path.exists(record.file_path):
                attachments_db[record.id] = record
        except Exception as exc:
            print(f"Invalid attachment skipped: {exc}")


def _find_resource_by_filename(filename: str) -> Optional[ResourceFile]:
    needle = _normalize_text(filename)
    if not needle:
        return None
    for record in resource_files_db.values():
        if _normalize_text(record.filename) == needle:
            return record
    return None


def _find_latest_upload_path_by_suffix(filename_suffix: str) -> Optional[str]:
    """Find latest file in UPLOAD_DIR with the given suffix (case-insensitive)."""
    suffix = _normalize_text(filename_suffix).lower()
    if not suffix:
        return None

    candidates = []
    try:
        entries = os.listdir(UPLOAD_DIR)
    except OSError:
        return None

    for entry in entries:
        if entry.lower().endswith(suffix):
            full_path = os.path.join(UPLOAD_DIR, entry)
            if os.path.isfile(full_path):
                candidates.append(full_path)

    if not candidates:
        return None

    candidates.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return candidates[0]


def _attachment_exists(experiment_id: str, filename: str) -> bool:
    exp_id = _normalize_text(experiment_id)
    needle = _normalize_text(filename)
    if not (exp_id and needle):
        return False
    for item in attachments_db.values():
        if item.experiment_id == exp_id and _normalize_text(item.filename) == needle:
            return True
    return False


def _create_attachment_from_file(
    *,
    experiment_id: str,
    filename: str,
    source_path: str,
    content_type: str = "",
) -> Optional[Attachment]:
    exp_id = _normalize_text(experiment_id)
    fname = os.path.basename(_normalize_text(filename))
    src = _normalize_text(source_path)
    if not (exp_id and fname and src):
        return None
    if not os.path.exists(src):
        return None

    att_id = str(uuid.uuid4())
    safe_filename = fname.replace(" ", "_").replace("/", "_").replace("\\", "_")
    dest_path = os.path.join(UPLOAD_DIR, f"{att_id}_{safe_filename}")
    try:
        shutil.copyfile(src, dest_path)
    except Exception as exc:
        print(f"Failed to copy attachment source {src} -> {dest_path}: {exc}")
        return None

    media_type = content_type or mimetypes.guess_type(fname)[0] or "application/octet-stream"
    size = os.path.getsize(dest_path)
    record = Attachment(
        id=att_id,
        experiment_id=exp_id,
        filename=fname,
        file_path=dest_path,
        content_type=media_type,
        size=size,
        created_at=datetime.now(),
    )
    attachments_db[record.id] = record
    return record


def _any_attachment_exists(experiment_id: str, filenames: List[str]) -> bool:
    for name in filenames:
        if _attachment_exists(experiment_id, name):
            return True
    return False


def _ensure_default_attachments() -> bool:
    """Attach bundled guide/docs/templates to seeded experiments (idempotent)."""
    defaults = [
        {
            "notebook_path": "course/numpy-lab4.ipynb",
            "guides": ["lab4-numpy-guide.pdf", "lab4-numpy-guide.doc"],
            "templates": ["学号+姓名+实验四_202510.doc", "学号+姓名+实验四_202510.docx"],
        },
        {
            "notebook_path": "course/matplotlib-lab5.ipynb",
            "guides": ["lab5-matplotlib-guide.pdf", "lab5-matplotlib-guide.doc"],
            "templates": ["学号+姓名+实验五_202511.doc", "学号+姓名+实验五_202511.docx"],
        },
        {
            "notebook_path": "course/pandas-lab7.ipynb",
            "guides": ["lab7-pandas-guide.pdf", "lab7-pandas-guide.doc"],
            "templates": ["学号+姓名+实验七.doc", "学号+姓名+实验七.docx"],
        },
        {
            "notebook_path": "course/autodrive-vision-lab8.ipynb",
            "guides": ["lab8-autodrive-guide.pdf", "lab8-autodrive-guide.doc"],
            "templates": ["学号+姓名+综合实验.doc", "学号+姓名+综合实验.docx"],
        },
    ]

    created_any = False

    for entry in defaults:
        notebook_path = entry.get("notebook_path") or ""
        exp = _get_experiment_by_notebook_path(notebook_path)
        if exp is None:
            continue

        # Guides: attach at most one (prefer PDF, fallback to Word).
        guide_candidates = entry.get("guides", [])
        if not _any_attachment_exists(exp.id, guide_candidates):
            for guide_name in guide_candidates:
                src_path = _find_latest_upload_path_by_suffix(guide_name)
                if not src_path:
                    continue
                record = _create_attachment_from_file(
                    experiment_id=exp.id,
                    filename=guide_name,
                    source_path=src_path,
                    content_type=mimetypes.guess_type(guide_name)[0] or "",
                )
                if record:
                    created_any = True
                    print(f"[seed] Attached {guide_name} -> {exp.title}")
                    break

        # Templates: prefer .doc when present, fallback to .docx.
        template_names = entry.get("templates", [])
        if not _any_attachment_exists(exp.id, template_names):
            for template_name in template_names:
                resource = _find_resource_by_filename(template_name)
                if resource is None:
                    continue
                record = _create_attachment_from_file(
                    experiment_id=exp.id,
                    filename=resource.filename,
                    source_path=resource.file_path,
                    content_type=resource.content_type or "",
                )
                if record:
                    created_any = True
                    print(f"[seed] Attached {resource.filename} -> {exp.title}")
                    break  # Only attach one template variant (.doc preferred via ordering).

    if created_any:
        _save_attachment_registry()

    return created_any


def _cleanup_seeded_attachments() -> bool:
    """Remove duplicate seeded attachments (e.g. doc+docx templates, pdf+doc guides).

    Keep at most one guide (prefer PDF) and one template (prefer .doc, fallback .docx).
    Only touches known seeded filenames.
    """
    groups = [
        {
            "notebook_path": "course/numpy-lab4.ipynb",
            "guides": ["lab4-numpy-guide.pdf", "lab4-numpy-guide.doc"],
            "templates": ["学号+姓名+实验四_202510.doc", "学号+姓名+实验四_202510.docx"],
        },
        {
            "notebook_path": "course/matplotlib-lab5.ipynb",
            "guides": ["lab5-matplotlib-guide.pdf", "lab5-matplotlib-guide.doc"],
            "templates": ["学号+姓名+实验五_202511.doc", "学号+姓名+实验五_202511.docx"],
        },
        {
            "notebook_path": "course/pandas-lab7.ipynb",
            "guides": ["lab7-pandas-guide.pdf", "lab7-pandas-guide.doc"],
            "templates": ["学号+姓名+实验七.doc", "学号+姓名+实验七.docx"],
        },
        {
            "notebook_path": "course/autodrive-vision-lab8.ipynb",
            "guides": ["lab8-autodrive-guide.pdf", "lab8-autodrive-guide.doc"],
            "templates": ["学号+姓名+综合实验.doc", "学号+姓名+综合实验.docx"],
        },
    ]

    removed_any = False

    def _remove_by_filename(exp_id: str, filename: str):
        nonlocal removed_any
        needle = _normalize_text(filename)
        if not needle:
            return
        to_remove = [
            (att_id, item)
            for att_id, item in attachments_db.items()
            if item.experiment_id == exp_id and _normalize_text(item.filename) == needle
        ]
        for att_id, item in to_remove:
            attachments_db.pop(att_id, None)
            removed_any = True
            if item and os.path.exists(item.file_path):
                try:
                    os.remove(item.file_path)
                except OSError:
                    pass

    for group in groups:
        exp = _get_experiment_by_notebook_path(group.get("notebook_path") or "")
        if exp is None:
            continue

        # Guide: prefer PDF, otherwise keep the first existing in list order.
        guide_candidates = group.get("guides", [])
        guide_keep = None
        for name in guide_candidates:
            if _attachment_exists(exp.id, name):
                guide_keep = name
                break
        if guide_keep:
            for name in guide_candidates:
                if name != guide_keep and _attachment_exists(exp.id, name):
                    _remove_by_filename(exp.id, name)

        # Template: prefer .doc, fallback .docx.
        template_candidates = group.get("templates", [])
        template_keep = None
        for name in template_candidates:
            if _attachment_exists(exp.id, name):
                template_keep = name
                break
        if template_keep:
            for name in template_candidates:
                if name != template_keep and _attachment_exists(exp.id, name):
                    _remove_by_filename(exp.id, name)

    if removed_any:
        _save_attachment_registry()

    return removed_any


def _is_pdf_attachment(attachment: Attachment) -> bool:
    lower_filename = attachment.filename.lower()
    return attachment.content_type == "application/pdf" or lower_filename.endswith(".pdf")


def _is_word_filename(filename: str) -> bool:
    lower_filename = filename.lower()
    return lower_filename.endswith(".docx") or lower_filename.endswith(".doc")


def _find_paired_word_attachment(pdf_attachment: Attachment) -> Optional[Attachment]:
    base_name = os.path.splitext(pdf_attachment.filename)[0]
    candidates: List[Attachment] = []

    for item in attachments_db.values():
        if item.experiment_id != pdf_attachment.experiment_id:
            continue
        if os.path.splitext(item.filename)[0] != base_name:
            continue
        if not _is_word_filename(item.filename):
            continue
        if not os.path.exists(item.file_path):
            continue
        candidates.append(item)

    if not candidates:
        return None

    # Prefer docx when both doc and docx exist.
    candidates.sort(key=lambda item: 0 if item.filename.lower().endswith(".docx") else 1)
    return candidates[0]

@app.post("/api/teacher/experiments/{experiment_id}/attachments")
async def upload_attachments(
    experiment_id: str,
    files: List[UploadFile] = File(...)
):
    """上传附件"""
    if experiment_id not in experiments_db:
        raise HTTPException(status_code=404, detail="实验不存在")
    
    uploaded_files = []
    
    for file in files:
        # Generate unique ID and filename
        att_id = str(uuid.uuid4())
        # Prevent filename collision
        safe_filename = file.filename.replace(" ", "_")
        file_path = os.path.join(UPLOAD_DIR, f"{att_id}_{safe_filename}")
        
        # Save to disk
        try:
            with open(file_path, "wb") as buffer:
                shutil.copyfileobj(file.file, buffer)
        except Exception as e:
            print(f"Error saving file {file.filename}: {e}")
            continue
            
        # Create metadata
        attachment = Attachment(
            id=att_id,
            experiment_id=experiment_id,
            filename=file.filename,
            file_path=file_path,
            content_type=file.content_type or "application/octet-stream",
            size=os.path.getsize(file_path),
            created_at=datetime.now()
        )
        
        attachments_db[att_id] = attachment
        uploaded_files.append(attachment)
    
    if uploaded_files:
        _save_attachment_registry()

    return uploaded_files

@app.get("/api/experiments/{experiment_id}/attachments", response_model=List[Attachment])
async def list_attachments(experiment_id: str):
    """获取实验附件列表"""
    return [
        att for att in attachments_db.values()
        if att.experiment_id == experiment_id
    ]

@app.get("/api/attachments/{attachment_id}/download")
async def download_attachment(attachment_id: str):
    """下载附件"""
    if attachment_id not in attachments_db:
        raise HTTPException(status_code=404, detail="附件不存在")
    
    att = attachments_db[attachment_id]
    if not os.path.exists(att.file_path):
        raise HTTPException(status_code=404, detail="文件物理路径不存在")
        
    lower_filename = att.filename.lower()
    is_pdf = att.content_type == "application/pdf" or lower_filename.endswith(".pdf")
    is_ppt = (
        att.content_type in [
            "application/vnd.ms-powerpoint",
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ]
        or lower_filename.endswith(".ppt")
        or lower_filename.endswith(".pptx")
    )
    content_disposition = "inline" if (is_pdf or is_ppt) else "attachment"
    
    # Ensure Content-Type is correct for common preview file types
    if is_pdf:
        media_type = "application/pdf"
    elif lower_filename.endswith(".pptx"):
        media_type = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    elif lower_filename.endswith(".ppt"):
        media_type = "application/vnd.ms-powerpoint"
    else:
        media_type = att.content_type
    
    # Use ASCII filename for inline display to prevent header encoding issues in some browsers
    response_filename = "document.pdf" if is_pdf else att.filename
    
    return FileResponse(
        path=att.file_path,
        filename=response_filename,
        media_type=media_type,
        content_disposition_type=content_disposition
    )


# ==================== 资源文件管理 ====================

@app.post("/api/admin/resources/upload")
async def upload_resource_file(
    teacher_username: str,
    file: UploadFile = File(...)
):
    """管理员上传资源文件"""
    _ensure_teacher(teacher_username)

    if not file.filename:
        raise HTTPException(status_code=400, detail="文件名不能为空")

    original_filename = os.path.basename(file.filename)
    extension = os.path.splitext(original_filename)[1].lower()
    if extension not in ALLOWED_RESOURCE_EXTENSIONS:
        raise HTTPException(status_code=400, detail="暂不支持该文件类型")

    safe_filename = original_filename.replace(" ", "_").replace("/", "_").replace("\\", "_")
    resource_id = str(uuid.uuid4())
    file_path = os.path.join(UPLOAD_DIR, f"resource_{resource_id}_{safe_filename}")

    try:
        with open(file_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"文件保存失败: {exc}") from exc

    file_size = os.path.getsize(file_path)
    if file_size <= 0:
        if os.path.exists(file_path):
            os.remove(file_path)
        raise HTTPException(status_code=400, detail="上传文件为空")

    inferred_content_type = file.content_type or mimetypes.guess_type(original_filename)[0] or "application/octet-stream"
    record = ResourceFile(
        id=resource_id,
        filename=original_filename,
        file_path=file_path,
        file_type=extension.lstrip("."),
        content_type=inferred_content_type,
        size=file_size,
        created_at=datetime.now(),
        created_by=teacher_username,
    )
    resource_files_db[record.id] = record
    _save_resource_registry()
    return _resource_to_payload(record)


@app.get("/api/admin/resources")
async def list_resource_files(
    teacher_username: str,
    name: Optional[str] = None,
    file_type: Optional[str] = None
):
    """管理员查看资源文件列表"""
    _ensure_teacher(teacher_username)
    items = _list_resource_records(name_filter=name or "", type_filter=file_type or "")
    payload_items = [_resource_to_payload(item) for item in items]
    return {"total": len(payload_items), "items": payload_items}


@app.get("/api/admin/resources/{resource_id}")
async def get_resource_file_detail(resource_id: str, teacher_username: str):
    """管理员查看资源文件详情"""
    _ensure_teacher(teacher_username)
    record = _get_resource_or_404(resource_id)
    _ensure_resource_file_exists(record)

    payload = _resource_to_payload(record)
    preview_mode = payload["preview_mode"]
    if preview_mode in {"markdown", "text"}:
        payload["preview_text"] = _read_text_preview(record.file_path)
    elif preview_mode == "docx":
        payload["preview_text"] = _read_docx_preview(record.file_path)
    else:
        payload["preview_text"] = ""
    return payload


@app.delete("/api/admin/resources/{resource_id}")
async def delete_resource_file(resource_id: str, teacher_username: str):
    """管理员删除资源文件"""
    _ensure_teacher(teacher_username)
    record = _get_resource_or_404(resource_id)

    if os.path.exists(record.file_path):
        try:
            os.remove(record.file_path)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"删除文件失败: {exc}") from exc

    resource_files_db.pop(resource_id, None)
    _save_resource_registry()
    return {"message": "资源文件已删除", "id": resource_id}


@app.get("/api/admin/resources/{resource_id}/preview")
async def preview_resource_file(resource_id: str, teacher_username: str):
    """在线预览资源文件"""
    _ensure_teacher(teacher_username)
    record = _get_resource_or_404(resource_id)
    _ensure_resource_file_exists(record)

    preview_mode = _resource_preview_mode(record)
    if preview_mode != "pdf":
        raise HTTPException(status_code=400, detail="该文件类型不支持二进制在线预览")

    return FileResponse(
        path=record.file_path,
        filename="document.pdf",
        media_type="application/pdf",
        content_disposition_type="inline",
    )


@app.get("/api/admin/resources/{resource_id}/download")
async def download_resource_file(resource_id: str, teacher_username: str):
    """下载资源文件"""
    _ensure_teacher(teacher_username)
    record = _get_resource_or_404(resource_id)
    _ensure_resource_file_exists(record)

    media_type = record.content_type or mimetypes.guess_type(record.filename)[0] or "application/octet-stream"
    return FileResponse(
        path=record.file_path,
        filename=record.filename,
        media_type=media_type,
        content_disposition_type="attachment",
    )


@app.get("/api/student/resources")
async def list_student_resource_files(
    student_id: str,
    name: Optional[str] = None,
    file_type: Optional[str] = None
):
    """学生查看资源文件列表"""
    _ensure_student(student_id)
    items = _list_resource_records(name_filter=name or "", type_filter=file_type or "")
    payload_items = [_resource_to_payload(item, route_prefix="/api/student/resources") for item in items]
    return {"total": len(payload_items), "items": payload_items}


@app.get("/api/student/resources/{resource_id}")
async def get_student_resource_file_detail(resource_id: str, student_id: str):
    """学生查看资源文件详情"""
    _ensure_student(student_id)
    record = _get_resource_or_404(resource_id)
    _ensure_resource_file_exists(record)

    payload = _resource_to_payload(record, route_prefix="/api/student/resources")
    preview_mode = payload["preview_mode"]
    if preview_mode in {"markdown", "text"}:
        payload["preview_text"] = _read_text_preview(record.file_path)
    elif preview_mode == "docx":
        payload["preview_text"] = _read_docx_preview(record.file_path)
    else:
        payload["preview_text"] = ""
    return payload


@app.get("/api/student/resources/{resource_id}/preview")
async def preview_student_resource_file(resource_id: str, student_id: str):
    """学生在线预览资源文件"""
    _ensure_student(student_id)
    record = _get_resource_or_404(resource_id)
    _ensure_resource_file_exists(record)

    preview_mode = _resource_preview_mode(record)
    if preview_mode != "pdf":
        raise HTTPException(status_code=400, detail="该文件类型不支持二进制在线预览")

    return FileResponse(
        path=record.file_path,
        filename="document.pdf",
        media_type="application/pdf",
        content_disposition_type="inline",
    )


@app.get("/api/student/resources/{resource_id}/download")
async def download_student_resource_file(resource_id: str, student_id: str):
    """学生下载资源文件"""
    _ensure_student(student_id)
    record = _get_resource_or_404(resource_id)
    _ensure_resource_file_exists(record)

    media_type = record.content_type or mimetypes.guess_type(record.filename)[0] or "application/octet-stream"
    return FileResponse(
        path=record.file_path,
        filename=record.filename,
        media_type=media_type,
        content_disposition_type="attachment",
    )


@app.get("/api/student-submissions/{pdf_id}/download")
async def download_submission_pdf(pdf_id: str, teacher_username: Optional[str] = None):
    """下载学生提交的PDF文件"""
    if pdf_id not in submission_pdfs_db:
        raise HTTPException(status_code=404, detail="提交PDF不存在")

    record = submission_pdfs_db[pdf_id]
    if not os.path.exists(record.file_path):
        raise HTTPException(status_code=404, detail="PDF文件不存在")

    if teacher_username and is_teacher(teacher_username):
        record.viewed = True
        record.viewed_at = datetime.now()
        record.viewed_by = teacher_username

    return FileResponse(
        path=record.file_path,
        filename=record.filename,
        media_type="application/pdf",
        content_disposition_type="inline",
    )

# ==================== AI集成接口 ====================

class AISharedConfigResponse(BaseModel):
    api_key: str = ""
    chat_model: str = DEFAULT_AI_SHARED_CONFIG["chat_model"]
    reasoner_model: str = DEFAULT_AI_SHARED_CONFIG["reasoner_model"]
    base_url: str = DEFAULT_AI_SHARED_CONFIG["base_url"]
    system_prompt: str = DEFAULT_AI_SHARED_CONFIG["system_prompt"]


class AISharedConfigUpdateRequest(BaseModel):
    teacher_username: str = Field(..., min_length=1, max_length=80)
    api_key: str = Field(default="", max_length=512)
    chat_model: str = Field(default=DEFAULT_AI_SHARED_CONFIG["chat_model"], min_length=1, max_length=120)
    reasoner_model: str = Field(default=DEFAULT_AI_SHARED_CONFIG["reasoner_model"], min_length=1, max_length=120)
    base_url: str = Field(default=DEFAULT_AI_SHARED_CONFIG["base_url"], min_length=1, max_length=500)
    system_prompt: str = Field(default=DEFAULT_AI_SHARED_CONFIG["system_prompt"], min_length=1, max_length=4000)


class AIWebSearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=200)
    limit: int = Field(default=5, ge=1, le=8)


def _strip_html_tags(value: str) -> str:
    if not value:
        return ""
    text = re.sub(r"<[^>]+>", " ", value)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _decode_duckduckgo_redirect(url: str) -> str:
    value = html.unescape(url or "").strip()
    if not value:
        return ""
    parsed = urlparse(value)
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        uddg = parse_qs(parsed.query).get("uddg")
        if uddg and uddg[0]:
            return unquote(uddg[0])
    return value


def _extract_duckduckgo_results(html_text: str, limit: int) -> List[Dict[str, str]]:
    link_pattern = re.compile(
        r'<a[^>]*class="result__a"[^>]*href="(?P<url>[^"]+)"[^>]*>(?P<title>.*?)</a>',
        re.IGNORECASE | re.DOTALL,
    )
    snippet_pattern = re.compile(
        r'class="result__snippet"[^>]*>(?P<snippet>.*?)</',
        re.IGNORECASE | re.DOTALL,
    )

    output: List[Dict[str, str]] = []
    seen_urls = set()
    for link_match in link_pattern.finditer(html_text or ""):
        url = _decode_duckduckgo_redirect(link_match.group("url"))
        if not url or url in seen_urls:
            continue

        title = _strip_html_tags(link_match.group("title"))
        nearby_html = (html_text or "")[link_match.end(): link_match.end() + 2200]
        snippet_match = snippet_pattern.search(nearby_html)
        snippet = _strip_html_tags(snippet_match.group("snippet")) if snippet_match else ""

        output.append({
            "title": title or url,
            "url": url,
            "snippet": snippet[:240],
        })
        seen_urls.add(url)
        if len(output) >= limit:
            break
    return output


def _extract_bing_results(html_text: str, limit: int) -> List[Dict[str, str]]:
    pattern = re.compile(
        r'<li class="b_algo".*?<a href="(?P<url>[^"]+)"[^>]*>(?P<title>.*?)</a>.*?(?:<p>(?P<snippet>.*?)</p>)?',
        re.IGNORECASE | re.DOTALL,
    )

    output: List[Dict[str, str]] = []
    seen_urls = set()
    for match in pattern.finditer(html_text or ""):
        url = html.unescape(match.group("url") or "").strip()
        if not url or url in seen_urls:
            continue
        title = _strip_html_tags(match.group("title"))
        snippet = _strip_html_tags(match.group("snippet") or "")
        output.append({
            "title": title or url,
            "url": url,
            "snippet": snippet[:240],
        })
        seen_urls.add(url)
        if len(output) >= limit:
            break
    return output


def _extract_bing_rss_results(xml_text: str, limit: int) -> List[Dict[str, str]]:
    output: List[Dict[str, str]] = []
    seen_urls = set()

    if not xml_text:
        return output

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return output

    for item in root.findall(".//item"):
        url = (item.findtext("link") or "").strip()
        if not url or url in seen_urls:
            continue

        title = html.unescape((item.findtext("title") or "").strip())
        snippet = html.unescape((item.findtext("description") or "").strip())
        output.append({
            "title": title or url,
            "url": url,
            "snippet": _strip_html_tags(snippet)[:240],
        })
        seen_urls.add(url)
        if len(output) >= limit:
            break

    return output


def _extract_duckduckgo_instant_results(payload: Dict, limit: int) -> List[Dict[str, str]]:
    output: List[Dict[str, str]] = []
    seen_urls = set()

    def _append_result(title: str, url: str, snippet: str):
        cleaned_url = (url or "").strip()
        if not cleaned_url or cleaned_url in seen_urls:
            return
        output.append({
            "title": (title or cleaned_url).strip(),
            "url": cleaned_url,
            "snippet": (snippet or "").strip()[:240],
        })
        seen_urls.add(cleaned_url)

    abstract = _strip_html_tags(str(payload.get("AbstractText") or ""))
    abstract_url = str(payload.get("AbstractURL") or "").strip()
    abstract_title = str(payload.get("Heading") or "").strip() or abstract_url
    if abstract and abstract_url:
        _append_result(abstract_title, abstract_url, abstract)

    related = payload.get("RelatedTopics") or []
    for item in related:
        if len(output) >= limit:
            break

        if isinstance(item, dict) and isinstance(item.get("Topics"), list):
            topics = item.get("Topics") or []
        else:
            topics = [item]

        for topic in topics:
            if len(output) >= limit:
                break
            if not isinstance(topic, dict):
                continue
            topic_url = str(topic.get("FirstURL") or "").strip()
            topic_text = _strip_html_tags(str(topic.get("Text") or ""))
            topic_title = topic_text.split(" - ", 1)[0] if topic_text else topic_url
            _append_result(topic_title, topic_url, topic_text)

    return output[:limit]


def _request_search_html(url: str, *, params: Optional[dict] = None, data: Optional[dict] = None) -> str:
    method = "POST" if data is not None else "GET"
    response = requests.request(
        method,
        url,
        params=params,
        data=data,
        timeout=12,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        },
    )
    response.raise_for_status()
    response.encoding = response.encoding or "utf-8"
    return response.text


def _is_datetime_query(query: str) -> bool:
    normalized = (query or "").strip().lower()
    if not normalized:
        return False
    patterns = [
        r"(今天|现在|当前).*(几号|日期|时间|几点|星期)",
        r"(几号|日期|时间|几点|星期).*(今天|现在|当前)",
        r"(what\s+date|what\s+time|current\s+date|current\s+time|today's\s+date)",
        r"(北京时间|上海时间|中国时间|china\s+time|beijing\s+time)",
    ]
    return any(re.search(pattern, normalized) for pattern in patterns)


def _build_search_queries(query: str) -> List[str]:
    base = (query or "").strip()
    if not base:
        return []

    if not _is_datetime_query(base):
        return [base]

    candidates = [
        f"{base} 实时日期 时间 星期",
        "中国 当前 日期 时间 北京时间 星期几",
        base,
    ]
    output: List[str] = []
    for item in candidates:
        value = (item or "").strip()
        if value and value not in output:
            output.append(value)
    return output


def _request_network_time(url: str) -> Dict[str, str]:
    response = requests.get(
        url,
        timeout=8,
        allow_redirects=True,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Cache-Control": "no-cache",
        },
    )
    response.raise_for_status()
    date_header = (response.headers.get("Date") or "").strip()
    if not date_header:
        raise ValueError("response missing Date header")

    parsed = parsedate_to_datetime(date_header)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)

    local_time = parsed.astimezone()
    return {
        "source": url,
        "http_date": date_header,
        "utc_iso": parsed.astimezone(timezone.utc).isoformat(),
        "local_iso": local_time.isoformat(),
        "local_readable": local_time.strftime("%Y-%m-%d %H:%M:%S %Z"),
    }


def _fetch_network_time() -> Tuple[Optional[Dict[str, str]], List[str]]:
    providers = [
        "https://www.bing.com/",
        "https://www.baidu.com/",
        "https://www.cloudflare.com/",
    ]
    errors: List[str] = []
    for provider_url in providers:
        try:
            return _request_network_time(provider_url), errors
        except (requests.RequestException, ValueError) as exc:
            errors.append(f"{provider_url}: {exc}")
    return None, errors


@app.get("/api/ai/config", response_model=AISharedConfigResponse)
async def get_ai_shared_config(username: str):
    normalized_user = _normalize_text(username)
    if not normalized_user:
        raise HTTPException(status_code=400, detail="username不能为空")
    if not _is_known_user(normalized_user):
        raise HTTPException(status_code=404, detail="用户不存在")
    return AISharedConfigResponse(**ai_shared_config_db)


@app.put("/api/ai/config", response_model=AISharedConfigResponse)
async def update_ai_shared_config(payload: AISharedConfigUpdateRequest):
    teacher_username = _normalize_text(payload.teacher_username)
    _ensure_teacher(teacher_username)

    updated = _normalize_ai_shared_config(payload.dict())
    ai_shared_config_db.update(updated)
    _save_ai_shared_config()
    return AISharedConfigResponse(**ai_shared_config_db)


@app.get("/api/ai/network-time")
async def ai_network_time():
    system_now = datetime.now().astimezone()
    network_time, errors = _fetch_network_time()
    return {
        "network_available": bool(network_time),
        "network_time": network_time,
        "system_time": {
            "local_iso": system_now.isoformat(),
            "local_readable": system_now.strftime("%Y-%m-%d %H:%M:%S %Z"),
            "utc_iso": system_now.astimezone(timezone.utc).isoformat(),
        },
        "errors": errors[:3],
    }


@app.post("/api/ai/web-search")
async def ai_web_search(payload: AIWebSearchRequest):
    query = (payload.query or "").strip()
    if not query:
        raise HTTPException(status_code=400, detail="query 不能为空")

    limit = int(payload.limit or 5)
    search_queries = _build_search_queries(query)
    search_errors: List[str] = []
    results: List[Dict[str, str]] = []
    provider = ""
    resolved_query = ""

    for search_query in search_queries:
        try:
            ddg_html = _request_search_html("https://duckduckgo.com/html/", data={"q": search_query})
            results = _extract_duckduckgo_results(ddg_html, limit)
            provider = "duckduckgo"
            if results:
                resolved_query = search_query
                break
        except requests.RequestException as exc:
            search_errors.append(f"DuckDuckGo [{search_query}]: {exc}")

    if not results:
        for search_query in search_queries:
            try:
                bing_html = _request_search_html(
                    "https://www.bing.com/search",
                    params={"q": search_query, "ensearch": "1"},
                )
                results = _extract_bing_results(bing_html, limit)
                provider = "bing"
                if results:
                    resolved_query = search_query
                    break
            except requests.RequestException as exc:
                search_errors.append(f"Bing [{search_query}]: {exc}")

    if not results:
        for search_query in search_queries:
            try:
                bing_rss = _request_search_html(
                    "https://www.bing.com/search",
                    params={"q": search_query, "format": "rss"},
                )
                results = _extract_bing_rss_results(bing_rss, limit)
                provider = "bing-rss"
                if results:
                    resolved_query = search_query
                    break
            except requests.RequestException as exc:
                search_errors.append(f"Bing RSS [{search_query}]: {exc}")

    if not results:
        for search_query in search_queries:
            try:
                ddg_response = requests.get(
                    "https://api.duckduckgo.com/",
                    params={
                        "q": search_query,
                        "format": "json",
                        "no_html": "1",
                        "no_redirect": "1",
                        "skip_disambig": "1",
                    },
                    timeout=12,
                    headers={
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                    },
                )
                ddg_response.raise_for_status()
                results = _extract_duckduckgo_instant_results(ddg_response.json(), limit)
                provider = "duckduckgo-instant"
                if results:
                    resolved_query = search_query
                    break
            except (requests.RequestException, ValueError) as exc:
                search_errors.append(f"DuckDuckGo Instant [{search_query}]: {exc}")

    if not results and search_errors:
        raise HTTPException(status_code=502, detail=f"联网搜索不可用：{'; '.join(search_errors)}")

    return {
        "query": query,
        "resolved_query": resolved_query or query,
        "provider": provider or "none",
        "count": len(results),
        "results": results,
    }


@app.post("/api/ai/code-review")
async def ai_code_review(code: str, language: str = "python"):
    """AI代码审查"""
    # 这里集成AI模型进行代码审查
    # 示例返回
    return {
        "issues": [
            {"line": 5, "type": "warning", "message": "变量名不规范"},
            {"line": 12, "type": "error", "message": "缺少异常处理"}
        ],
        "suggestions": [
            "建议添加类型注解",
            "考虑使用列表推导式优化性能"
        ],
        "overall_score": 85
    }

@app.post("/api/ai/explain-code")
async def ai_explain_code(code: str):
    """AI代码解释"""
    return {
        "explanation": "这段代码实现了...",
        "key_concepts": ["循环", "条件判断", "列表操作"],
        "complexity": "O(n)"
    }

@app.post("/api/ai/debug-help")
async def ai_debug_help(code: str, error_message: str):
    """AI调试帮助"""
    return {
        "possible_causes": [
            "数组越界",
            "类型不匹配"
        ],
        "suggestions": [
            "检查循环索引范围",
            "使用try-except捕获异常"
        ],
        "fixed_code": "# 修复后的代码..."
    }

@app.post("/api/ai/chat")
async def ai_chat(question: str, context: Optional[str] = None):
    """AI问答助手"""
    return {
        "answer": "根据你的问题...",
        "related_topics": ["Python基础", "数据结构"],
        "references": ["官方文档链接"]
    }

@app.get("/api/attachments/{attachment_id}/download-word")
async def download_attachment_word(attachment_id: str):
    """Prefer Word attachment for download; fallback to original attachment."""
    if attachment_id not in attachments_db:
        raise HTTPException(status_code=404, detail="attachment not found")

    att = attachments_db[attachment_id]
    if not os.path.exists(att.file_path):
        raise HTTPException(status_code=404, detail="attachment file not found")

    target_attachment = att
    if _is_pdf_attachment(att):
        paired_word = _find_paired_word_attachment(att)
        if paired_word is not None:
            target_attachment = paired_word

    lower_filename = target_attachment.filename.lower()
    if lower_filename.endswith(".docx"):
        media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    elif lower_filename.endswith(".doc"):
        media_type = "application/msword"
    elif lower_filename.endswith(".pdf"):
        media_type = "application/pdf"
    elif lower_filename.endswith(".pptx"):
        media_type = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    elif lower_filename.endswith(".ppt"):
        media_type = "application/vnd.ms-powerpoint"
    else:
        media_type = target_attachment.content_type or "application/octet-stream"

    return FileResponse(
        path=target_attachment.file_path,
        filename=target_attachment.filename,
        media_type=media_type,
        content_disposition_type="attachment",
    )


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)







