"""Base publisher interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path


class Publisher(ABC):
    """Base publisher interface for social platforms."""
    
    @abstractmethod
    def publish(self, media_path: Path, caption: str, **kwargs) -> bool:
        """Publish media with caption.
        
        Returns:
            True if successful, False otherwise
        """
        pass
    
    @abstractmethod
    def is_authenticated(self) -> bool:
        """Check if publisher is authenticated."""
        pass
