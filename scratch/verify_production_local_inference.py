import asyncio
import json
import websockets
import time

async def main():
    uri = "ws://127.0.0.1:8000/ws"
    print(f"Connecting to live server at {uri}...")
    async with websockets.connect(uri) as ws:
        print("Connected!")
        # Consume greeting or initial state
        try:
            while True:
                msg = await asyncio.wait_for(ws.recv(), timeout=1.0)
                print(f"[Initial WS] {msg[:120]}")
        except asyncio.TimeoutError:
            pass

        # Send reasoning command that bypasses rule engine
        test_cmd = "what is the capital of Japan?"
        print(f"Sending reasoning command: '{test_cmd}'...")
        await ws.send(json.dumps({
            "event": "INJECT_TEXT",
            "data": {"text": test_cmd}
        }))

        # Listen for execution response
        start = time.time()
        while time.time() - start < 10:
            try:
                msg = await asyncio.wait_for(ws.recv(), timeout=2.0)
                data = json.loads(msg)
                print(f"[Server Event] Type={data.get('type') or data.get('event')} | Data={data.get('data')}")
            except asyncio.TimeoutError:
                break

if __name__ == "__main__":
    asyncio.run(main())
