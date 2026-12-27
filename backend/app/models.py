"""SQLAlchemy 数据模型（对应必做项3的数据对象）"""
from sqlalchemy import Column, Integer, String, Text, JSON, DateTime, Boolean, Float, text
from sqlalchemy.sql import func

from app.database import Base


class User(Base):
    """用户表：区分角色权限

    role 取值：
      - HR         拥有全部权限（查看 + 修改 + 触发AI）
      - INTERVIEWER 只读权限（不能修改、不能触发AI）
    """
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(100), nullable=False, unique=True, index=True)
    display_name = Column(String(100), nullable=True)
    # 角色：HR | INTERVIEWER，默认 HR
    role = Column(String(30), nullable=False, default="HR", server_default="HR", index=True)
    # 密码哈希（bcrypt）。允许为空以兼容改造前创建的老用户，
    # 老用户未设置密码时无法通过密码登录，需用初始化脚本重置。
    password_hash = Column(String(255), nullable=True)
    # 账号是否启用：停用后即使 token 有效也会被拒绝
    is_active = Column(Boolean, nullable=False, default=True, server_default=text("1"), index=True)
    # 最后登录时间（便于审计异常登录）
    last_login_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class Job(Base):
    """职位表：存储职位名称与结构化要求列表"""
    __tablename__ = "jobs"

    id = Column(Integer, primary_key=True, index=True)
    job_title = Column(String(200), nullable=False)
    requirements = Column(JSON, nullable=False)  # 存储结构化要求列表
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class Candidate(Base):
    """候选人表：存储候选人基本信息与简历全文"""
    __tablename__ = "candidates"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    current_company = Column(String(200), nullable=True)
    resume_text = Column(Text, nullable=False)  # 简历全文文本
    status = Column(String(50), default="待分析")  # 待分析 | 分析中 | 已完成
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class ScreeningResult(Base):
    """筛选结果表：存储AI结构化分析输出与人工复核记录"""
    __tablename__ = "screening_results"

    id = Column(Integer, primary_key=True, index=True)
    job_id = Column(Integer, nullable=False)
    candidate_id = Column(Integer, nullable=False)

    # AI输出字段（结构化JSON）
    matched = Column(JSON, default=list)   # 已满足的要求列表
    unmatched = Column(JSON, default=list)  # 未满足的要求列表
    insufficient = Column(JSON, default=list)  # 证据不足的要求列表
    advantages = Column(Text, nullable=True)
    risks = Column(Text, nullable=True)
    suggested_questions = Column(JSON, default=list)
    suggest_next_step = Column(String(100), nullable=True)

    # 人工复核字段
    need_human_review = Column(Boolean, default=True)
    human_decision = Column(String(50), nullable=True)  # passed | pending | rejected
    human_comment = Column(Text, nullable=True)

    # AI原始返回（用于调试）
    ai_raw_response = Column(Text, nullable=True)

    # AI 模式标识：live（真实模型）/ mock（主动Mock）/ mock_fallback（异常降级）
    ai_mode = Column(String(30), default="mock")
    # 降级时记录原始错误信息，便于排查
    ai_error = Column(Text, nullable=True)
    # 实际使用的模型名（如 qwen3.8-flash）
    ai_model = Column(String(100), nullable=True)
    # 本次分析是否用到了企业知识库 RAG 增强
    knowledge_used = Column(Boolean, default=False)

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class OperationLog(Base):
    """操作日志表：记录写操作的主体、对象与变更前后值

    result 取值：SUCCESS | FAIL
    """
    __tablename__ = "operation_logs"

    id = Column(Integer, primary_key=True, index=True)
    # 操作人（当前无登录体系时可为空）
    operator_id = Column(Integer, nullable=True, index=True)
    # 操作人角色：HR | INTERVIEWER
    operator_role = Column(String(30), nullable=False, default="HR", server_default="HR")
    # 目标对象类型：job | candidate | screening_result | airun
    target_type = Column(String(50), nullable=False, index=True)
    # 目标对象主键
    target_id = Column(Integer, nullable=True, index=True)
    # 动作：CREATE | UPDATE | DELETE | REVIEW | ANALYZE
    action = Column(String(100), nullable=False)
    # 变更前/后的快照（JSON 便于回溯）
    before_value = Column(JSON, nullable=True)
    after_value = Column(JSON, nullable=True)
    # 执行结果：SUCCESS | FAIL
    result = Column(String(20), nullable=False, default="SUCCESS", server_default="SUCCESS", index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class AIRunLog(Base):
    """AI 运行记录表：沉淀每次 AI 分析的输入摘要、输出结果与人工复核结论

    run_status 取值：SUCCESS | FAIL
    """
    __tablename__ = "ai_run_logs"

    id = Column(Integer, primary_key=True, index=True)
    candidate_id = Column(Integer, nullable=False, index=True)
    # 任务名：如 resume_screening
    task_name = Column(String(100), nullable=False, default="resume_screening")
    # 输入摘要（避免存储整份简历）
    input_summary = Column(Text, nullable=True)
    # AI 结构化输出（JSON）
    output_result = Column(JSON, nullable=True)
    # 运行状态：SUCCESS | FAIL
    run_status = Column(String(20), nullable=False, default="SUCCESS", server_default="SUCCESS", index=True)
    # 提示词版本号，便于回溯不同版本 Prompt 的效果
    prompt_version = Column(String(50), nullable=True)
    # 模型版本（如 qwen3.8-flash）
    model_version = Column(String(100), nullable=True)
    need_human_review = Column(Boolean, nullable=False, default=True)
    human_decision = Column(String(50), nullable=True)  # passed | pending | rejected
    human_comment = Column(Text, nullable=True)
    # 执行耗时（单位：秒）
    execution_time = Column(Float, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
