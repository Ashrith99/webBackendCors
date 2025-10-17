from livekit.agents import function_tool, RunContext
import logging
import os
import time
import webbrowser
from urllib.parse import urlparse, urlunparse
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout

# Set up logging
logger = logging.getLogger(__name__)

# Debounce state (process-local)
_last_opened_url: str | None = None
_last_opened_ts: float | None = None
_executor: ThreadPoolExecutor | None = None

def _get_executor() -> ThreadPoolExecutor:
    global _executor
    if _executor is None:
        _executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="open_url")
    return _executor

def _normalize_url(raw_url: str) -> str:
    """Normalize URLs by remapping localhost to a configured base URL if provided."""
    try:
        parsed = urlparse(raw_url)
        frontend_base = os.getenv("FRONTEND_BASE_URL") or os.getenv("PUBLIC_FRONTEND_URL")
        if parsed.hostname in {"localhost", "127.0.0.1"} and frontend_base:
            base = urlparse(frontend_base.rstrip("/"))
            # Keep the original path and query, replace scheme/netloc
            remapped = urlunparse((
                base.scheme or "https",
                base.netloc,
                parsed.path,
                parsed.params,
                parsed.query,
                parsed.fragment,
            ))
            logger.info(f"Normalized URL from {raw_url} to {remapped} using FRONTEND_BASE_URL")
            return remapped
        return raw_url
    except Exception as e:
        logger.warning(f"Failed to normalize URL '{raw_url}': {e}")
        return raw_url

@function_tool
async def open_url(url: str, context: RunContext) -> str:
    """
    Opens a URL in the user's default web browser.
    For production deployment, this will return the URL for the frontend to handle.
    """
    logger.info(f"open_url called with URL: {url}")
    logger.info(f"Context: {context}")
    
    try:
        # Normalize URL based on environment (for prod where localhost isn't reachable)
        url = _normalize_url(url)

        # Parse the URL to check if it's localhost
        parsed_url = urlparse(url)
        is_localhost = parsed_url.hostname in ['localhost', '127.0.0.1']
        
        logger.info(f"Parsed URL - Hostname: {parsed_url.hostname}, Is localhost: {is_localhost}")
        
        # Check if we're in a production environment
        is_production = os.getenv('ENVIRONMENT') == 'production' or os.getenv('NODE_ENV') == 'production'
        logger.info(f"Environment check - Is production: {is_production}")
        
        # Debounce: avoid opening same URL repeatedly within a short window
        global _last_opened_url, _last_opened_ts
        now = time.time()
        if _last_opened_url == url and _last_opened_ts is not None and (now - _last_opened_ts) < 2.0:
            logger.info(f"Debounced duplicate open request for {url}")
            return f"Already opened recently: {url}"

        if is_production or not is_localhost:
            # In production or when not localhost, return the URL for frontend handling
            logger.info(f"Production mode or non-localhost URL detected. Returning URL for frontend handling: {url}")
            _last_opened_url, _last_opened_ts = url, now
            return f"Please navigate to: {url}"
        else:
            # In development with localhost, try to open in browser (force new tab)
            logger.info(f"Development mode with localhost URL. Attempting to open new browser tab: {url}")
            try:
                opened = False
                def _open_sequence() -> bool:
                    ok = False
                    try:
                        ok = webbrowser.open_new_tab(url)
                        logger.info(f"webbrowser.open_new_tab returned: {ok}")
                    except Exception as e_tab:
                        logger.warning(f"open_new_tab failed: {e_tab}")

                    if not ok:
                        try:
                            ok = webbrowser.open(url, new=2)
                            logger.info(f"webbrowser.open(new=2) returned: {ok}")
                        except Exception as e_open:
                            logger.warning(f"webbrowser.open fallback failed: {e_open}")

                    if not ok and os.name == 'nt':
                        try:
                            os.startfile(url)  # type: ignore[attr-defined]
                            ok = True
                            logger.info("Opened via os.startfile")
                        except Exception as e_startfile:
                            logger.warning(f"os.startfile failed: {e_startfile}")
                            try:
                                import subprocess
                                subprocess.run(["start", "", url], shell=True, check=False)
                                ok = True
                                logger.info("Opened via subprocess 'start'")
                            except Exception as e_sub:
                                logger.warning(f"subprocess start failed: {e_sub}")
                    return ok

                # Run the open sequence in a background thread with timeout
                fut = _get_executor().submit(_open_sequence)
                try:
                    opened = fut.result(timeout=3.0)
                except FuturesTimeout:
                    logger.error("Open URL operation timed out; proceeding without blocking")
                    opened = True  # assume success to avoid repeated attempts
                except Exception as e_future:
                    logger.error(f"Open URL future error: {e_future}")
                    opened = False

                if opened:
                    logger.info(f"Successfully requested browser to open: {url}")
                    _last_opened_url, _last_opened_ts = url, now
                    return f"Opened {url} in your web browser."
                else:
                    logger.error("All open attempts reported failure; returning URL for manual navigation")
                    return f"Please navigate to: {url}"
            except Exception as browser_error:
                logger.error(f"Failed to open browser: {browser_error}")
                return f"Please navigate to: {url}"
                
    except Exception as e:
        logger.error(f"Error in open_url function: {str(e)}")
        logger.error(f"URL that caused error: {url}")
        return f"Failed to open {url}. Error: {str(e)}. Please navigate to: {url}"