import asyncio
import json
import websockets
import time

async def main():
    uri = "ws://127.0.0.1:8000/ws"
    print(f"Connecting to live server at {uri}...")
    async with websockets.connect(uri) as ws:
        print("Connected!")
        # Consume initial events (e.g. startup greeting or STATE)
        try:
            greeting = await asyncio.wait_for(ws.recv(), timeout=2.0)
            print("Received initial event:", greeting)
        except asyncio.TimeoutError:
            pass

        # Send command
        test_cmd = "open notepad"
        print(f"Sending INJECT_TEXT: '{test_cmd}'...")
        await ws.send(json.dumps({
            "event": "INJECT_TEXT",
            "data": {"text": test_cmd}
        }))

        # Listen for events for 8 seconds
        start = time.time()
        while time.time() - start < 8:
            try:
                msg = await asyncio.wait_for(ws.recv(), timeout=2.0)
                data = json.loads(msg)
                print(f"[WS EVENT] Type={data.get('type') or data.get('event')} | Data={data.get('data')}")
            except asyncio.TimeoutError:
                break

if __name__ == "__main__":
    asyncio.run(main())
