"""网盘库资源浏览与移动接口。"""
from __future__ import annotations

import logging
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from database import get_db
from services.episode_completeness_service import episode_completeness

from services.netdisk_library_service import (
    list_netdisk_library,
    list_netdisk_media_library,
    move_netdisk_to_emby,
)

logger = logging.getLogger(__name__)
router = APIRouter()


class MoveToEmbyPayload(BaseModel):
    source_paths: list[str] = Field(min_length=1, max_length=100)


@router.get("/netdisk/library")
def get_netdisk_library(
    background_tasks: BackgroundTasks,
    path: str | None = Query(None, description="网盘库内的当前目录"),
    include_stats: bool = Query(False, description="是否获取文件夹文件数和总大小"),
    view: Literal["directory", "media"] = Query("directory", description="directory=当前目录，media=TMDB 剧集卡片"),
    refresh: bool = Query(False, description="是否强制刷新"),
    db: Session = Depends(get_db),
):
    """列出网盘库当前目录，并返回对应的 Emby 目标路径。"""
    try:
        if view == "media":
            return list_netdisk_media_library(
                include_stats,
                db=db,
                refresh=refresh,
                background_tasks=background_tasks,
            )
        return list_netdisk_library(
            path,
            include_stats,
            db=db,
            refresh=refresh,
            background_tasks=background_tasks,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("读取网盘库失败 | path=%s", path)
        raise HTTPException(status_code=502, detail="网盘库读取失败") from exc


@router.get("/netdisk/library/completeness")
def get_episode_completeness(
    background_tasks: BackgroundTasks,
    tmdb_id: int = Query(..., ge=1),
    season_number: int | None = Query(None, ge=1),
    db: Session = Depends(get_db),
):
    """按 TMDB 季集清单只读核对 RSS、qB、网盘库和 Emby 目标目录。"""
    try:
        return episode_completeness(
            db,
            tmdb_id,
            season_number=season_number,
            background_tasks=background_tasks,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("电视剧集数核对失败 | tmdb_id=%s season=%s", tmdb_id, season_number)
        raise HTTPException(status_code=502, detail="电视剧集数核对失败") from exc


@router.post("/netdisk/move-to-emby")
def move_netdisk_library_to_emby(
    payload: MoveToEmbyPayload,
    db: Session = Depends(get_db),
):
    """把选中的网盘库资源移动到对应的 Emby 库路径。"""
    try:
        return move_netdisk_to_emby(payload.source_paths, db=db)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("网盘库移动失败 | count=%d", len(payload.source_paths))
        raise HTTPException(status_code=502, detail="网盘库移动失败") from exc
