import os
import time
import logging
from typing import List

logger = logging.getLogger("KeyManager")

class GeminiKeyPool:
    def __init__(self):
        raw_keys = os.getenv("GEMINI_API_KEYS", "") or os.getenv("GEMINI_API_KEY", "")
        self.keys: List[str] = [k.strip() for k in raw_keys.split(",") if k.strip()]
        self.current_idx = 0
        self.disabled_until = {}

    def get_key(self) -> str:
        if not self.keys:
            return ""

        now = time.time()
        # Ishlayotgan kalitni topish
        for _ in range(len(self.keys)):
            key = self.keys[self.current_idx]
            self.current_idx = (self.current_idx + 1) % len(self.keys)
            
            if self.disabled_until.get(key, 0) <= now:
                return key

        # Agar barchasi vaqtincha limitda bo'lsa, eng kam kutadiganni qaytarish
        return self.keys[self.current_idx]

    def report_rate_limit(self, key: str, cooldown_seconds: int = 40):
        """Limitga tushgan kalitni 40 soniyaga dam olishga jo'natadi."""
        logger.warning(f"Kalit {key[:10]}... 429 limitga tushdi. {cooldown_seconds}s dam oladi.")
        self.disabled_until[key] = time.time() + cooldown_seconds

key_pool = GeminiKeyPool()
