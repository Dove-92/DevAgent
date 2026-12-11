"""Shared stage sampling extracted from the real GPU probe; no eager torch import."""
from contextlib import contextmanager
import asyncio
import threading
import time
import psutil


async def prepare_llm(factory):
    """Keep cold imports off the loop; finish setup before lifespan closes clients."""
    job = asyncio.create_task(asyncio.to_thread(factory))
    try:
        return await asyncio.shield(job)
    except asyncio.CancelledError:
        # Cancelling to_thread does not stop its thread. Do not let initialization
        # create HTTP clients after the application's cleanup has already run.
        try:
            await asyncio.shield(job)
        except Exception as exc:
            from backend.core.logger import get_logger
            get_logger(__name__).error("llm.cancelled_setup_failed", error=exc, exc_info=True)
        raise


@contextmanager
def logged_phase(name, task_id):
    """Use existing redacting logger and sampler; never log question/source payloads."""
    from backend.core.logger import get_logger, request_id_context
    logger = get_logger("backend.agents.repo_qa.resources")
    records = []
    with request_id_context(str(task_id)):
        try:
            with measure_phase(name, records) as entry:
                logger.info("repo_qa.stage_started", stage=name, resources=entry["before"])
                yield
        except BaseException as exc:
            logger.error("repo_qa.stage_failed", stage=name, error_type=type(exc).__name__,
                         error_code=getattr(exc, "code", None), error=exc, exc_info=True)
            raise
        finally:
            if records:
                logger.info("repo_qa.stage_finished", stage=name, measurement=records[0])

class ResourceSampler:
    def __init__(self):
        self.stop = threading.Event()
        self.process = psutil.Process()
        self.peak_rss = self.process.memory_info().rss
        self.minimum_ram = psutil.virtual_memory().available
        self.thread = threading.Thread(target=self._sample, daemon=True)

    def _sample(self):
        while not self.stop.wait(.05):
            self.peak_rss = max(self.peak_rss, self.process.memory_info().rss)
            self.minimum_ram = min(self.minimum_ram, psutil.virtual_memory().available)

    def start(self):
        self.thread.start()
        return self

    def finish(self):
        self.stop.set()
        self.thread.join()


def snapshot(torch):
    free, total = torch.cuda.mem_get_info()
    return {"rss_mib": round(psutil.Process().memory_info().rss / 2**20, 2),
            "ram_available_mib": round(psutil.virtual_memory().available / 2**20, 2),
            "cuda_allocated_mib": round(torch.cuda.memory_allocated() / 2**20, 2),
            "cuda_reserved_mib": round(torch.cuda.memory_reserved() / 2**20, 2),
            "vram_free_mib": round(free / 2**20, 2), "vram_total_mib": round(total / 2**20, 2)}


@contextmanager
def measure_phase(name, phases):
    """Sample one phase without importing torch or initializing CUDA for measurement."""
    import sys

    def reading():
        torch = sys.modules.get("torch")
        if torch is not None and torch.cuda.is_initialized():
            torch.cuda.synchronize()
            return snapshot(torch)
        return {"rss_mib": round(psutil.Process().memory_info().rss / 2**20, 2),
                "ram_available_mib": round(psutil.virtual_memory().available / 2**20, 2),
                **dict.fromkeys(("cuda_allocated_mib", "cuda_reserved_mib", "vram_free_mib", "vram_total_mib"))}

    before = reading()
    torch = sys.modules.get("torch")
    if torch is not None and torch.cuda.is_initialized():
        torch.cuda.reset_peak_memory_stats()
    entry = {"name": name, "status": "running", "before": before}
    phases.append(entry)
    sampler = ResourceSampler().start()
    started = time.perf_counter()
    try:
        yield entry
        entry["status"] = "passed"
    except BaseException as exc:
        entry.update(status="failed", error_type=type(exc).__name__)
        raise
    finally:
        try:
            entry["after"] = reading()
            torch = sys.modules.get("torch")
            if torch is not None and torch.cuda.is_initialized():
                entry.update(peak_cuda_allocated_mib=round(torch.cuda.max_memory_allocated() / 2**20, 2),
                             peak_cuda_reserved_mib=round(torch.cuda.max_memory_reserved() / 2**20, 2))
        finally:
            sampler.finish()
            entry.update(seconds=round(time.perf_counter() - started, 3),
                         peak_rss_mib=round(max(sampler.peak_rss / 2**20, before["rss_mib"], entry.get("after", {}).get("rss_mib", 0)), 2),
                         minimum_available_ram_mib=round(min(sampler.minimum_ram / 2**20, before["ram_available_mib"], entry.get("after", {}).get("ram_available_mib", float("inf"))), 2))

