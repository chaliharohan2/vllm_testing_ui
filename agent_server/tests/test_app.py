import json

from agent_server.app import build_app
from agent_server.llm import LLMResponse

from .conftest import call


def sse_events(text):
    return [json.loads(line[5:]) for line in text.splitlines() if line.startswith("data:")]


async def test_chat_streams_and_is_stored_with_its_artifact(aiohttp_client, db, fake_llm, tmp_path):
    fake_llm([
        LLMResponse(tool_calls=[call("create_artifact", title="Page", type="html", content="<h1>Hi</h1>")]),
        LLMResponse(text="Here it is."),
    ])
    client = await aiohttp_client(build_app(db))
    response = await client.post("/api/chat", json={
        "message": {"content": "Make a page"}, "tools": ["artifacts", "nonsense"], "workdir": str(tmp_path),
        "settings": {"model": "m", "temperature": 0.2}})
    events = sse_events(await response.text())
    assert events[0]["type"] == "start" and events[0]["title"] == "Make a page"
    assert events[-1]["type"] == "done" and events[-1]["status"] == "completed"
    chat_id = events[0]["chat_id"]

    chats = await (await client.get("/api/chats")).json()
    assert chats["chats"][0]["id"] == chat_id
    loaded = await (await client.get(f"/api/chats/{chat_id}")).json()
    assert loaded["chat"]["settings"]["tools"] == ["artifacts"]
    answer = loaded["messages"][1]
    link = answer["content"].split("(#artifact/")[1].split(")")[0]
    artifact_id, version = link.split("/")
    artifact = await (await client.get(f"/api/artifacts/{artifact_id}?version={version}")).json()
    assert artifact["content"] == "<h1>Hi</h1>" and artifact["kind"] == "html"
    assert (await client.delete(f"/api/chats/{chat_id}")).status == 200
    assert (await client.get(f"/api/artifacts/{artifact_id}")).status == 404


async def test_follow_up_replays_the_stored_turn(aiohttp_client, db, fake_llm, tmp_path):
    fake = fake_llm([LLMResponse(tool_calls=[call("list_files")]), LLMResponse(text="Empty."),
                     LLMResponse(text="Still empty.")])
    client = await aiohttp_client(build_app(db))
    body = {"message": {"content": "List"}, "tools": ["files"], "workdir": str(tmp_path), "settings": {"model": "m"}}
    first = sse_events(await (await client.post("/api/chat", json=body)).text())
    body.update(chatId=first[0]["chat_id"], message={"content": "Again"}, tools=[])
    await (await client.post("/api/chat", json=body)).text()
    replayed = fake.requests[2]["messages"]
    assert [m["role"] for m in replayed] == ["system", "user", "assistant", "tool", "assistant", "user"]
    assert fake.requests[2]["tools"] == []
    assert "Turned off now: list_files" in replayed[0]["content"]


async def test_rejects_a_relative_working_folder(aiohttp_client, db):
    client = await aiohttp_client(build_app(db))
    response = await client.post("/api/chat", json={"message": {"content": "x"}, "workdir": "rel/path",
                                                    "settings": {"model": "m"}})
    assert response.status == 400


async def test_servers_come_from_env_and_models_are_listed_per_server(aiohttp_client, aiohttp_server, db,
                                                                      monkeypatch):
    from aiohttp import web

    def models_app(model):
        async def models(request):
            return web.json_response({"data": [{"id": model}], "auth": request.headers.get("Authorization", "")})

        app = web.Application()
        app.router.add_get("/v1/models", models)
        return app

    a, b = await aiohttp_server(models_app("model-a")), await aiohttp_server(models_app("model-b"))
    monkeypatch.setenv("VLLM_SERVERS", f"Inkling=http://127.0.0.1:{a.port}, http://127.0.0.1:{b.port}/v1")
    monkeypatch.delenv("VLLM_API_KEY", raising=False)
    client = await aiohttp_client(build_app(db))

    servers = (await (await client.get("/api/servers")).json())["servers"]
    assert servers == [{"id": "s0", "label": "Inkling"}, {"id": "s1", "label": f"127.0.0.1:{b.port}"}]
    assert (await (await client.get("/api/servers/s0/models")).json())["data"] == [{"id": "model-a"}]
    other = await (await client.get("/api/servers/s1/models", headers={"X-Api-Key": "k"})).json()
    assert other["data"] == [{"id": "model-b"}] and other["auth"] == "Bearer k"
    assert (await client.get("/api/servers/s9/models")).status == 404


async def test_chat_goes_to_the_selected_server_and_rejects_unknown_ones(aiohttp_client, db, monkeypatch, tmp_path):
    seen = []

    async def fake_stream(config, *args, **kwargs):
        seen.append(config.base_url)
        return LLMResponse(text="ok")

    monkeypatch.setattr("agent_server.agent.stream_chat", fake_stream)
    monkeypatch.setenv("VLLM_SERVERS", "A=http://a:8000,B=http://b:8001")
    client = await aiohttp_client(build_app(db))

    def body(server):
        return {"message": {"content": "hi"}, "workdir": str(tmp_path), "settings": {"model": "m", "server": server}}

    for server in ("s1", "", "s0"):
        events = sse_events(await (await client.post("/api/chat", json=body(server))).text())
    assert seen == ["http://b:8001/v1", "http://a:8000/v1", "http://a:8000/v1"]
    loaded = await (await client.get(f"/api/chats/{events[0]['chat_id']}")).json()
    assert loaded["chat"]["settings"]["server"] == "s0"

    refused = await client.post("/api/chat", json=body("http://evil:1"))
    assert refused.status == 400 and "Unknown server" in (await refused.json())["error"]
