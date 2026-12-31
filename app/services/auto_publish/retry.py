"""Retry mechanism with exponential backoff."""

from __future__ import annotations

import logging
import time
from typing import Callable, Any
from functools import wraps

logger = logging.getLogger(__name__)


def retry_with_backoff(
    max_retries: int = 3,
    initial_delay: float = 1.0,
    backoff_factor: float = 2.0,
    max_delay: float = 60.0,
    exceptions: tuple = (Exception,)
):
    """Decorator for retrying functions with exponential backoff.
    
    Args:
        max_retries: Maximum number of retry attempts
        initial_delay: Initial delay in seconds
        backoff_factor: Multiplier for delay after each retry
        max_delay: Maximum delay between retries
        exceptions: Tuple of exceptions to catch
        
    Example:
        @retry_with_backoff(max_retries=5, initial_delay=2.0)
        def upload_video(path):
            # ... upload logic
            pass
    """
    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(*args, **kwargs) -> Any:
            delay = initial_delay
            last_exception = None
            
            for attempt in range(max_retries + 1):
                try:
                    return func(*args, **kwargs)
                    
                except exceptions as e:
                    last_exception = e
                    
                    if attempt == max_retries:
                        logger.error(
                            f"{func.__name__} failed after {max_retries} retries: {e}"
                        )
                        raise
                    
                    logger.warning(
                        f"{func.__name__} failed (attempt {attempt + 1}/{max_retries + 1}): {e}. "
                        f"Retrying in {delay:.1f}s..."
                    )
                    
                    time.sleep(delay)
                    delay = min(delay * backoff_factor, max_delay)
            
            # Should not reach here, but just in case
            raise last_exception
        
        return wrapper
    return decorator


class RetryableTask:
    """Wrapper for tasks that need retry logic."""
    
    def __init__(
        self,
        func: Callable,
        max_retries: int = 3,
        initial_delay: float = 1.0,
        backoff_factor: float = 2.0
    ):
        """Initialize retryable task.
        
        Args:
            func: Function to execute
            max_retries: Maximum retries
            initial_delay: Initial delay in seconds
            backoff_factor: Backoff multiplier
        """
        self.func = func
        self.max_retries = max_retries
        self.initial_delay = initial_delay
        self.backoff_factor = backoff_factor
        
        self.attempts = 0
        self.last_error = None
    
    def execute(self, *args, **kwargs) -> tuple[bool, Any | None]:
        """Execute task with retry logic.
        
        Returns:
            Tuple of (success: bool, result: Any | None)
        """
        delay = self.initial_delay
        
        for attempt in range(self.max_retries + 1):
            self.attempts = attempt + 1
            
            try:
                result = self.func(*args, **kwargs)
                logger.info(f"Task succeeded on attempt {attempt + 1}")
                return True, result
                
            except Exception as e:
                self.last_error = str(e)
                
                if attempt == self.max_retries:
                    logger.error(
                        f"Task failed after {self.max_retries} retries: {e}"
                    )
                    return False, None
                
                logger.warning(
                    f"Task failed (attempt {attempt + 1}/{self.max_retries + 1}): {e}. "
                    f"Retrying in {delay:.1f}s..."
                )
                
                time.sleep(delay)
                delay *= self.backoff_factor
        
        return False, None
