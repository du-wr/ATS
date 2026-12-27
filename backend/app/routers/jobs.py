"""职位管理API"""
from typing import List

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app import models, schemas
from app.database import get_db
from app.deps import get_current_user, require_role

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


@router.post("/", response_model=schemas.JobResponse)
def create_job(
    job: schemas.JobCreate,
    db: Session = Depends(get_db),
    _: models.User = Depends(require_role(["HR"])),
):
    """创建职位并配置要求（仅 HR）"""
    db_job = models.Job(
        job_title=job.job_title,
        requirements=[req.model_dump() for req in job.requirements]
    )
    db.add(db_job)
    db.commit()
    db.refresh(db_job)
    return db_job


@router.get("/", response_model=List[schemas.JobResponse])
def get_jobs(
    db: Session = Depends(get_db),
    _: models.User = Depends(get_current_user),
):
    """获取所有职位（需登录；HR 与 INTERVIEWER 均可读）"""
    return db.query(models.Job).order_by(models.Job.id.desc()).all()


@router.get("/{job_id}", response_model=schemas.JobResponse)
def get_job(
    job_id: int,
    db: Session = Depends(get_db),
    _: models.User = Depends(get_current_user),
):
    """获取单个职位（需登录）"""
    job = db.query(models.Job).filter(models.Job.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="职位不存在")
    return job


@router.put("/{job_id}", response_model=schemas.JobResponse)
def update_job(
    job_id: int,
    job_update: schemas.JobUpdate,
    db: Session = Depends(get_db),
    _: models.User = Depends(require_role(["HR"])),
):
    """更新职位（标题或要求，传什么改什么；仅 HR）"""
    db_job = db.query(models.Job).filter(models.Job.id == job_id).first()
    if not db_job:
        raise HTTPException(status_code=404, detail="职位不存在")
    if job_update.job_title is not None:
        db_job.job_title = job_update.job_title
    if job_update.requirements is not None:
        db_job.requirements = [req.model_dump() for req in job_update.requirements]
    db.commit()
    db.refresh(db_job)
    return db_job


@router.delete("/{job_id}")
def delete_job(
    job_id: int,
    db: Session = Depends(get_db),
    _: models.User = Depends(require_role(["HR"])),
):
    """删除职位（仅 HR）"""
    db_job = db.query(models.Job).filter(models.Job.id == job_id).first()
    if not db_job:
        raise HTTPException(status_code=404, detail="职位不存在")
    db.delete(db_job)
    db.commit()
    return {"status": "success", "message": f"职位 #{job_id} 已删除"}
