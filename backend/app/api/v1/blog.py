from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import CacheKey, CacheTTL, get_or_set, invalidate_blog
from app.core.dependencies import get_db
from app.core.rbac import Permission, enforce_permission
from app.core.security import RequestContext, get_current_context
from app.models.blog import BlogPost
from app.schemas.errors import ErrorCode, ErrorResponse

router = APIRouter(prefix="/blog", tags=["blog"])


class BlogPostCreate(BaseModel):
    slug: str = Field(..., min_length=3, max_length=180)
    title: str = Field(..., min_length=3, max_length=220)
    excerpt: str = Field(..., min_length=8, max_length=400)
    content: str = Field(..., min_length=20)
    status: Literal["draft", "published"] = "draft"


class BlogPostUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=3, max_length=220)
    excerpt: str | None = Field(default=None, min_length=8, max_length=400)
    content: str | None = Field(default=None, min_length=20)
    status: Literal["draft", "published"] | None = None


def _admin_only(ctx: RequestContext) -> None:
    enforce_permission(ctx, Permission.PLATFORM_CONTENT_MANAGE)


@router.get("/posts")
async def list_posts(
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    async def _load() -> dict[str, object]:
        result = await db.execute(
            select(BlogPost)
            .where(BlogPost.status == "published")
            .order_by(BlogPost.published_at.desc().nullslast(), BlogPost.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        rows = result.scalars().all()
        return {
            "items": [
                {
                    "slug": row.slug,
                    "title": row.title,
                    "excerpt": row.excerpt,
                    "published_at": row.published_at.isoformat() if row.published_at else None,
                }
                for row in rows
            ]
        }

    return await get_or_set(CacheKey.blog_list(limit, offset), _load, CacheTTL.BLOG_LIST)


@router.get("/posts/{slug}")
async def get_post(slug: str, db: AsyncSession = Depends(get_db)) -> dict[str, object]:
    async def _load() -> dict[str, object] | None:
        result = await db.execute(
            select(BlogPost).where(BlogPost.slug == slug, BlogPost.status == "published")
        )
        row = result.scalar_one_or_none()
        if row is None:
            return None
        return {
            "slug": row.slug,
            "title": row.title,
            "excerpt": row.excerpt,
            "content": row.content,
            "status": row.status,
            "published_at": row.published_at.isoformat() if row.published_at else None,
        }

    post = await get_or_set(CacheKey.blog_post(slug), _load, CacheTTL.BLOG_POST)
    if post is None:
        raise HTTPException(
            status_code=404,
            detail=ErrorResponse.create(
                code=ErrorCode.RESOURCE_NOT_FOUND,
                message="Post not found.",
            ).dict(),
        )
    return post


@router.post("/posts")
async def create_post(
    payload: BlogPostCreate,
    ctx: RequestContext = Depends(get_current_context),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    _admin_only(ctx)

    exists = await db.execute(select(BlogPost).where(BlogPost.slug == payload.slug))
    if exists.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=409,
            detail=ErrorResponse.create(
                code=ErrorCode.ALREADY_EXISTS,
                message="A post with this slug already exists.",
            ).dict(),
        )

    published_at = datetime.now(UTC) if payload.status == "published" else None
    post = BlogPost(
        slug=payload.slug,
        title=payload.title,
        excerpt=payload.excerpt,
        content=payload.content,
        status=payload.status,
        author_id=str(ctx.user_id),
        published_at=published_at,
    )
    db.add(post)
    await db.commit()
    await invalidate_blog(post.slug)
    return {"id": str(post.id), "slug": post.slug}


@router.patch("/posts/{slug}", status_code=200)
async def update_post(
    slug: str,
    payload: BlogPostUpdate,
    ctx: RequestContext = Depends(get_current_context),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    _admin_only(ctx)

    result = await db.execute(select(BlogPost).where(BlogPost.slug == slug))
    post = result.scalar_one_or_none()
    if post is None:
        raise HTTPException(
            status_code=404,
            detail=ErrorResponse.create(
                code=ErrorCode.RESOURCE_NOT_FOUND,
                message="Post not found.",
            ).dict(),
        )

    if payload.title is not None:
        post.title = payload.title
    if payload.excerpt is not None:
        post.excerpt = payload.excerpt
    if payload.content is not None:
        post.content = payload.content
    if payload.status is not None:
        post.status = payload.status
        if payload.status == "published" and post.published_at is None:
            post.published_at = datetime.now(UTC)

    await db.commit()
    await invalidate_blog(post.slug)
    return {"id": str(post.id), "slug": post.slug}
