import asyncio
import json
import websockets
import time

async def test_live_confirmation_flow():
    uri = "ws://127.0.0.1:8000/ws"
    print(f"[TEST] Connecting to {uri}...")
    
    events_received = []
    
    async with websockets.connect(uri) as ws:
        print("[TEST] Connected to Buddy WebSocket!")
        
        async def listen_loop():
            try:
                while True:
                    msg = await ws.recv()
                    data = json.loads(msg)
                    event_type = data.get("event")
                    print(f"  <-- [WS EVENT] {event_type}: {data.get('data')}")
                    events_received.append(data)
            except asyncio.CancelledError:
                pass
            except Exception as e:
                print(f"[TEST] Listen loop closed: {e}")

        listener = asyncio.create_task(listen_loop())
        
        # Give 1 second to settle
        await asyncio.sleep(1)
        
        # 1. Send the command:
        cmd = "Send a WhatsApp message to Rahul saying this is a runtime test"
        print(f"\n[TEST] Step 1: Sending user command: '{cmd}'")
        await ws.send(json.dumps({
            "event": "INJECT_TEXT",
            "data": {"text": cmd}
        }))
        
        # Wait for confirmation request or goal waiting
        print("[TEST] Waiting up to 10 seconds for goal creation and confirmation prompt...")
        waited = 0
        while waited < 10:
            await asyncio.sleep(1)
            waited += 1
            # Check logs/events
        
        # 2. Send "yes"
        print("\n[TEST] Step 2: Sending confirmation: 'yes'")
        await ws.send(json.dumps({
            "event": "INJECT_TEXT",
            "data": {"text": "yes"}
        }))
        
        # Wait up to 15 seconds for execution
        print("[TEST] Waiting up to 15 seconds for goal execution / completion...")
        waited = 0
        while waited < 15:
            await asyncio.sleep(1)
            waited += 1

        listener.cancel()
        print("\n[TEST] Completed test run. Total events received:", len(events_received))

if __name__ == "__main__":
    asyncio.run(test_live_confirmation_flow())
