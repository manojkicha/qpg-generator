"""API v1 router package."""

from fastapi import APIRouter

api_router = APIRouter(prefix="/api/v1")

from . import question_papers
from . import documents
from . import books
from . import catalog
from . import auth
from . import exams

api_router.include_router(question_papers.router)
api_router.include_router(documents.router)
api_router.include_router(books.router)
api_router.include_router(catalog.router)
api_router.include_router(auth.router)
api_router.include_router(exams.router)