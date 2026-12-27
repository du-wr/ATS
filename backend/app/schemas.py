"""Pydantic 请求/响应模型（数据验证）"""
from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel

# --- 通用枚举取值（用 Literal 约束，避免非法值入库）---
UserRole = Literal["HR", "INTERVIEWER"]
LogResult = Literal["SUCCESS", "FAIL"]
RunStatus = Literal["SUCCESS", "FAIL"]


# --- User Schemas ---
class UserCreate(BaseModel):
    """创建用户请求"""
    username: str
    display_name: Optional[str] = None
    role: UserRole = "HR"
    # 可选：不传则无法用密码登录，需后续设置
    password: Optional[str] = None


class UserRoleUpdate(BaseModel):
    """更新用户角色请求"""
    role: UserRole


class LoginRequest(BaseModel):
    """登录请求"""
    username: str
    password: str


class ChangePasswordRequest(BaseModel):
    """修改密码请求"""
    old_password: str
    new_password: str


class TokenResponse(BaseModel):
    """登录成功响应"""
    access_token: str
    token_type: str = "bearer"
    expires_in: int  # 有效期（秒）
    user: "UserResponse"


class UserResponse(BaseModel):
    """用户响应"""
    id: int
    username: str
    display_name: Optional[str] = None
    role: str
    is_active: Optional[bool] = True
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


# --- OperationLog Schemas ---
class OperationLogCreate(BaseModel):
    """写入操作日志请求"""
    operator_id: Optional[int] = None
    operator_role: UserRole = "HR"
    target_type: str
    target_id: Optional[int] = None
    action: str
    before_value: Optional[dict] = None
    after_value: Optional[dict] = None
    result: LogResult = "SUCCESS"


class OperationLogResponse(BaseModel):
    """操作日志响应"""
    id: int
    operator_id: Optional[int] = None
    operator_role: str
    target_type: str
    target_id: Optional[int] = None
    action: str
    before_value: Optional[dict] = None
    after_value: Optional[dict] = None
    result: str
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


# --- AIRunLog Schemas ---
class AIRunLogCreate(BaseModel):
    """写入 AI 运行记录请求"""
    candidate_id: int
    task_name: str = "resume_screening"
    input_summary: Optional[str] = None
    output_result: Optional[dict] = None
    run_status: RunStatus = "SUCCESS"
    prompt_version: Optional[str] = None
    model_version: Optional[str] = None
    need_human_review: bool = True
    human_decision: Optional[str] = None
    human_comment: Optional[str] = None
    execution_time: Optional[float] = None


class AIRunLogResponse(BaseModel):
    """AI 运行记录响应"""
    id: int
    candidate_id: int
    task_name: str
    input_summary: Optional[str] = None
    output_result: Optional[dict] = None
    run_status: str
    prompt_version: Optional[str] = None
    model_version: Optional[str] = None
    need_human_review: bool
    human_decision: Optional[str] = None
    human_comment: Optional[str] = None
    execution_time: Optional[float] = None
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


# --- Job Schemas ---
class RequirementItem(BaseModel):
    """单条职位要求"""
    id: str
    text: str
    type: str  # "必须" 或 "加分"
    keyword: Optional[str] = None


class JobCreate(BaseModel):
    """创建职位请求"""
    job_title: str
    requirements: List[RequirementItem]


class JobUpdate(BaseModel):
    """更新职位请求（字段可选，只传要修改的）"""
    job_title: Optional[str] = None
    requirements: Optional[List[RequirementItem]] = None


class JobResponse(BaseModel):
    """职位响应"""
    id: int
    job_title: str
    requirements: List[RequirementItem]

    class Config:
        from_attributes = True


# --- Candidate Schemas ---
class CandidateCreate(BaseModel):
    """提交候选人请求"""
    name: str
    current_company: Optional[str] = None
    resume_text: str


class CandidateResponse(BaseModel):
    """候选人响应"""
    id: int
    name: str
    current_company: Optional[str] = None
    resume_text: str
    status: str

    class Config:
        from_attributes = True


# --- Screening Schemas ---
class ScreeningRequest(BaseModel):
    """触发筛选分析请求"""
    job_id: int
    candidate_id: int


class ScreeningResultResponse(BaseModel):
    """筛选结果响应（AI输出为含证据的结构化对象列表，用 dict 兼容不同模型输出）"""
    id: int
    job_id: int
    candidate_id: int
    matched: List[dict]
    unmatched: List[dict]
    insufficient: List[dict]
    advantages: Optional[str] = None
    risks: Optional[str] = None
    suggested_questions: List[str]
    suggest_next_step: Optional[str] = None
    need_human_review: bool
    human_decision: Optional[str] = None
    human_comment: Optional[str] = None
    ai_mode: Optional[str] = None  # live / mock / mock_fallback
    ai_error: Optional[str] = None  # 降级时记录原始错误信息
    ai_model: Optional[str] = None  # 实际使用的模型名（如 qwen3.8-flash）
    knowledge_used: Optional[bool] = None  # 本次分析是否用到了企业知识库（非持久化，仅响应时挂载）

    class Config:
        from_attributes = True


class HumanReviewRequest(BaseModel):
    """人工复核请求"""
    result_id: int
    decision: str  # passed | pending | rejected
    comment: Optional[str] = None


# TokenResponse 中引用了后续定义的 UserResponse，此处显式解析前向引用，
# 避免首次序列化时报 "UserResponse is not defined"
TokenResponse.model_rebuild()
