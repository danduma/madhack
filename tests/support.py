import asyncio
import uuid
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from orca.domain.models import ChatMessage


class FakeLoading:
    def __init__(self):
        self.events = []

    def start(self, name: str):
        self.events.append(("start", name))

    def end(self, name: str):
        self.events.append(("end", name))


class FakeSession:
    def __init__(self, available_agents=None, ask_agent_impl=None):
        self.available_agents = available_agents or []
        self.ask_agent_impl = ask_agent_impl
        self.loading = FakeLoading()
        self.streamed = []
        self.errors = []
        self.closed = False

    def stream(self, text: str):
        self.streamed.append(text)

    def close(self):
        self.closed = True

    def error(self, message: str, exception=None):
        self.errors.append((message, exception))

    def ask_agent(self, slug: str, prompt: str, timeout: int | None = None):
        if not self.ask_agent_impl:
            raise RuntimeError("ask_agent called without implementation")
        return self.ask_agent_impl(slug, prompt, timeout)


class FakeHandler:
    def __init__(self, session: FakeSession):
        self.session = session

    def begin(self, data):
        return self.session


def build_connected_agent(slug: str, name: str, description: str = ""):
    return SimpleNamespace(slug=slug, name=name, description=description)


def build_chat_message(
    message: str,
    *,
    thread_id: str = "thread-test",
    connected_agents=None,
    chat_history=None,
) -> ChatMessage:
    return ChatMessage(
        thread_id=thread_id,
        model="gpt-4o-mini",
        message=message,
        conversation_id=1,
        response_uuid=str(uuid.uuid4()),
        message_uuid=str(uuid.uuid4()),
        channel="test-channel",
        variables=[{"name": "DUMMY", "value": "1"}],
        url="http://test.local",
        response_mode="sync",
        stream_mode=False,
        connected_agents=connected_agents or [],
        chat_history=chat_history or [],
    )


def run_async(coro):
    return asyncio.run(coro)


def run_async_in_thread(coro):
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(asyncio.run, coro)
        return future.result()
