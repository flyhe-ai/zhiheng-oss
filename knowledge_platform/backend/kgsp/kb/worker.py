"""Synchronous scan entry point and the app's background consumer."""
import logging
import threading


def execute(knowledge, job):
    if job is None:
        return False
    try:
        knowledge.execute(job)
    except Exception as exc:
        knowledge.fail(job, exc)
    return True


class Worker:
    def __init__(self, knowledge):
        self.knowledge = knowledge
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True, name='knowledge-scan')

    def step(self):
        return execute(self.knowledge, self.knowledge.claim())

    def run(self):
        while not self.stop.is_set():
            try:
                if self.step():
                    continue
            except Exception:
                logging.getLogger(__name__).exception('知识任务队列不可用')
            self.stop.wait(1)
