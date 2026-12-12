"""单个模型请求循环内的消息视图：前缀冻结、上下文变化只追加，仅在压缩时重建前缀。

PydanticAI 每次请求都会按自身历史重新生成完整消息；这里记录冻结的前缀、追加的
上下文更新（以其插入时的历史长度为锚点）和压缩摘要，使相邻两次压缩之间发出的
消息序列只追加、不改写，便于供应商复用前缀缓存。

运行时插入的消息按来源识别：时间线记录自己插入的每条消息的 digest，中断恢复时从
请求审计继承；用户发送的同形 JSON 不在记录中，压缩时按真实用户消息原文保留。
"""
from __future__ import annotations

import copy

from tracefix.runtime.contracts import digest


def runtime_message_digest(message: dict) -> str:
    """消息来源登记用的标识：角色与内容的 digest。"""
    return digest({'role': message.get('role'), 'content': message.get('content')})


class RequestTimeline:
    def __init__(self, runtime_digests=()):
        self.head = None
        self.view = None
        self.updates = []
        self.summary = None
        self.cut = 0
        # 运行时插入消息的来源登记；恢复中断请求时由审计记录的 runtime_message_digests 继承。
        self.runtime_digests = set(runtime_digests)

    @property
    def established(self) -> bool:
        return self.head is not None

    @staticmethod
    def split(messages):
        """前缀为首条 user 消息及之前的 system 消息；没有 user 消息时只取开头的 system 消息。"""
        for index, message in enumerate(messages):
            if message.get('role') == 'user':
                return messages[:index + 1], messages[index + 1:]
            if message.get('role') != 'system':
                return messages[:index], messages[index:]
        return list(messages), []

    def establish(self, head, view, *, summary=None, cut=0):
        """建立或重建前缀；重建后旧的上下文更新已并入新前缀，全部清空。"""
        self.head = copy.deepcopy(head)
        self.view = copy.deepcopy(view)
        self.summary = copy.deepcopy(summary)
        self.cut = cut
        self.updates = []

    def append_update(self, anchor: int, message: dict, view):
        self.updates.append((anchor, copy.deepcopy(message)))
        self.runtime_digests.add(runtime_message_digest(message))
        self.view = copy.deepcopy(view)

    def is_runtime_message(self, message: dict) -> bool:
        """是否为本时间线（或被恢复的原请求）插入的运行时消息；用户输入永远返回 False。"""
        return runtime_message_digest(message) in self.runtime_digests

    def render(self, tail, *, summarized=True):
        """按冻结前缀、摘要、历史与锚定的上下文更新生成请求消息。

        summarized=False 时返回未压缩的完整视图，供审计和中断恢复使用。
        """
        start = self.cut if summarized else 0
        messages = copy.deepcopy(self.head)
        if summarized and self.summary is not None:
            messages.append(copy.deepcopy(self.summary))
        for position in range(start, len(tail)):
            messages.extend(copy.deepcopy(message) for anchor, message in self.updates if anchor == position)
            messages.append(copy.deepcopy(tail[position]))
        messages.extend(copy.deepcopy(message) for anchor, message in self.updates if anchor >= len(tail))
        return messages
