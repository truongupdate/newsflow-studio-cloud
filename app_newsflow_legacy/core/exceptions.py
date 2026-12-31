"""Exception hierarchy for NewsFlow AI Desktop.

File: app/core/exceptions.py
Purpose: Define a single rooted exception hierarchy so every layer can raise and
    catch domain-specific errors without leaking third-party exception types to
    the UI.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations


class NewsFlowError(Exception):
    """Base class for all NewsFlow domain exceptions.

    All application-specific exceptions inherit from this so callers can catch
    the entire family with a single ``except NewsFlowError`` clause.
    """


class ConfigError(NewsFlowError):
    """Raised when configuration is missing, malformed, or fails validation."""


class DatabaseError(NewsFlowError):
    """Raised for database connection, transaction, or migration failures."""


class RepositoryError(NewsFlowError):
    """Raised for repository-level data access failures."""


class CrawlError(NewsFlowError):
    """Raised when crawling a news source fails irrecoverably."""


class ExtractionError(NewsFlowError):
    """Raised when article extraction fails to produce a usable result."""


class AIProviderError(NewsFlowError):
    """Raised when an AI provider call fails or returns an invalid response."""


class ScoringError(AIProviderError):
    """Raised when viral scoring fails (AI and fallback both unavailable)."""


class ScriptError(AIProviderError):
    """Raised when script generation fails or violates output constraints."""


class FactCheckError(NewsFlowError):
    """Raised when the fact-check pipeline fails."""



class TTSProviderError(NewsFlowError):
    """Raised when a text-to-speech provider call fails."""


class VisualError(NewsFlowError):
    """Raised when visual asset selection or generation fails."""


class RenderError(NewsFlowError):
    """Raised when video rendering fails or produces an invalid file."""


class CredentialVaultError(NewsFlowError):
    """Raised when encrypted credential material cannot be decoded safely."""

class TikTokUploadError(NewsFlowError):
    """Raised when a TikTok upload or queue operation fails."""
