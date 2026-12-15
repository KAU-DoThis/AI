import json
import queue
import threading
import time


class FakeSQS:
    def __init__(self):
        self.sent = queue.Queue()
        self.replies = queue.Queue()
        self.deleted = []
        self.fail_send = False
        self.fail_delete = False
        self.poll_threads = set()
        self.closed = False
        self.fail_receive = False
        self.send_gate = None

    def close(self):
        self.closed = True

    def send_message(self, QueueUrl, MessageBody):
        if self.send_gate:
            assert self.send_gate.wait(2)
        if self.fail_send:
            raise OSError('simulated send failure')
        self.sent.put((QueueUrl, json.loads(MessageBody)))
        return {'MessageId': 'mock'}

    def receive_message(self, QueueUrl, **kwargs):
        assert QueueUrl == 'agent-replies'
        if self.fail_receive:
            self.fail_receive = False
            raise OSError("receive")
        self.poll_threads.add(threading.get_ident())
        try:
            msg = self.replies.get(timeout=0.02)
        except queue.Empty:
            return {}
        return {'Messages': [msg]}

    def delete_message(self, QueueUrl, ReceiptHandle):
        assert QueueUrl == 'agent-replies'
        if self.fail_delete:
            self.fail_delete = False
            raise OSError('simulated ack failure')
        self.deleted.append(ReceiptHandle)

    def reply(self, request, *, result=None, ok=True, retryable=False, receipt=None, code="MODEL_UNAVAILABLE"):
        data = {'version': 1, 'request_id': request['request_id'], 'ok': ok, 'result': result,
                'error': None if ok else {'code': code, 'message': 'private reason', 'retryable': retryable}}
        self.replies.put({'Body': json.dumps(data),
                          'ReceiptHandle': receipt or request['request_id']})

    def next_llm(self):
        queue_name, request = self.sent.get(timeout=2)
        assert (queue_name, request["task"]) == ("llm", "llm.chat")
        return request


def until(predicate, timeout=1):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError('test condition not reached')
        time.sleep(0.005)



def finished(client, response):
    assert response.status_code == 202, response.text
    url = response.headers["Location"]
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        snapshot = client.get(url).json()
        if snapshot["status"] in {"completed", "failed", "cancelled"}:
            return snapshot
        time.sleep(.005)
    raise AssertionError("job did not finish")


def chat_result(content="ok", calls=None, structured=None):
    return dict(content=content, tool_calls=calls or [], finish_reason="tool_calls" if calls else "stop",
                structured_output=structured)


def direct_result(text):
    return chat_result(None, structured={"type": "DIRECT", "text": text})


def plan_result(steps, *, title="블록 점검", text="요청한 블록을 확인할게요."):
    return chat_result(None, structured={"type": "PLAN", "text": text, "plan": {"title": title, "steps": steps}})


def plan_step(title, *, description=None):
    return {"title": title, "description": description or title}

def assert_execution_tools(payload, *, web=False):
    expected = {"get_blocks", "get_waiting_funds", "get_transactions", "analyze_spending",
                "get_categories", "get_saving_goals", "get_saving_suggestions",
                "propose_block_transfer", "propose_saving_goal", "ask_user"}
    if web:
        expected.update({"web_search", "web_fetch"})
    assert {tool["name"] for tool in payload["tools"]} == expected
    assert len(payload["tools"]) == len(expected)


def assert_goal_schema(payload):
    assert not payload.get("tools")
    schema = payload["response_format"]["schema"]
    step = schema["oneOf"][1]["properties"]["plan"]["properties"]["steps"]["items"]
    assert set(step["properties"]) == set(step["required"]) == {"title", "description"}
    assert step["additionalProperties"] is False
