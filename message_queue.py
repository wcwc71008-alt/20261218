"""消息队列：用 Redis Streams 实现的两条队列。

- 任务队列（队列①）：存用户发来的消息。按用户分成 WORKER_COUNT 个分区，每个分区由一个 worker 负责。
  同一个用户的消息永远落在同一个分区、按先后顺序处理——两条消息同时到，也不会被两个 worker
  抢着跑（否则同一个用户的记忆和回复都会乱）。
- 回复队列（队列②）：存 Agent 处理完的结果，由回复服务取出后发回钉钉。

为什么用 Streams（XADD / XREADGROUP / XACK）而不是"发布/订阅"广播：
广播不存消息，订阅者当时不在线，消息就直接丢了；Streams 把消息存在 Redis 里，一条消息只会
交给消费组里的一个消费者，处理完 XACK 才算完成，程序中途退出、重启后还能把没处理完的接着处理。
"""

import json
import zlib

import redis


class TaskQueue:
    """任务队列：按用户分区，每个分区对应一个 worker。"""

    def __init__(self, conn: redis.Redis, name: str, partitions: int, max_len: int) -> None:
        self.conn = conn
        self.name = name
        self.partitions = partitions
        self.max_len = max_len

    def partition_of(self, user_id: str) -> int:
        """用户 id → 分区号。同一个 id 每次算出来都一样。"""
        return zlib.crc32(user_id.encode("utf-8")) % self.partitions

    def _key(self, partition: int) -> str:
        return f"{self.name}:{partition}"

    def _group(self, partition: int) -> str:
        return f"g{partition}"

    def _consumer(self, partition: int) -> str:
        return f"worker{partition}"

    def ensure_groups(self) -> None:
        """程序启动时给每个分区建消费组（已经存在就跳过）。id="0" 表示之前积压的消息也要处理。"""
        for partition in range(self.partitions):
            try:
                self.conn.xgroup_create(self._key(partition), self._group(partition), id="0", mkstream=True)
            except redis.ResponseError as exc:  # BUSYGROUP = 消费组已经存在
                if "BUSYGROUP" not in str(exc):
                    raise

    def backlog(self, partition: int) -> int:
        """这个分区里还没处理完的消息数 = 还没派发的 + 派发了但没确认的。

        不能直接用 XLEN：处理完的消息默认还留在流里，XLEN 只增不减，不代表积压。
        """
        key = self._key(partition)
        try:
            groups = self.conn.xinfo_groups(key)
        except redis.ResponseError:  # 流还不存在（还没人往里放过消息）
            return 0
        for group in groups:
            if group["name"] == self._group(partition):
                undelivered = self.conn.xrange(key, min=f"({group['last-delivered-id']}", count=self.max_len)
                return len(undelivered) + int(group["pending"])
        return self.conn.xlen(key)  # 消费组还没建：全部算积压

    def enqueue(self, user_id: str, payload: dict) -> bool:
        """入队。积压条数达到 max_len 返回 False，由调用方提示用户稍后再试。"""
        partition = self.partition_of(user_id)
        if self.backlog(partition) >= self.max_len:
            return False
        self.conn.xadd(self._key(partition), {"data": json.dumps(payload, ensure_ascii=False)})
        return True
    def take(self, partition: int, block_ms: int = 2000) -> tuple[str, dict] | None:
        """取一条新消息；block_ms 毫秒内没有新消息就返回 None。"""
        response = self.conn.xreadgroup(
            self._group(partition),
            self._consumer(partition),
            {self._key(partition): ">"},
            count=1,
            block=block_ms,
        )
        return _first_entry(response)

    def take_over_pending(self, partition: int) -> list[tuple[str, dict]]:
        """worker 刚启动时，认领这个分区里"取走了但没确认"的消息（上次程序中途退出留下的）。"""
        response = self.conn.xautoclaim(
            self._key(partition),
            self._group(partition),
            self._consumer(partition),
            min_idle_time=0,
            start_id="0-0",
            count=50,
        )
        # 返回值：[下一次开始的 id, [(消息 id, 字段), ...], 已从队列删除的 id]
        return _parse_entries(response[1])

    def ack(self, partition: int, message_id: str) -> None:
        """处理完了：告诉 Redis 这条消息可以划掉，并顺手裁掉流里的旧消息，别让流越积越长。

        每个分区只有一个 worker 按顺序处理，所以 message_id 之前的消息肯定都处理完了，可以一起裁掉。
        """
        key = self._key(partition)
        self.conn.xack(key, self._group(partition), message_id)
        # approximate 必须是 False：带"近似"标记的 MINID 裁剪在这个 Redis 版本里什么都不裁，也不报错。
        self.conn.xtrim(key, minid=message_id, approximate=False)


class ReplyQueue:
    """回复队列：只有一条，所有 worker 往里放结果，回复服务往外取。"""

    def __init__(self, conn: redis.Redis, name: str, max_len: int) -> None:
        self.conn = conn
        self.name = name
        self.max_len = max_len

    def ensure_group(self) -> None:
        try:
            self.conn.xgroup_create(self.name, "reply_service", id="0", mkstream=True)
        except redis.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    def enqueue(self, payload: dict) -> None:
        # 回复积压太多时丢掉最旧的（早就过期发不出去了），不能让新回复进不来。
        self.conn.xadd(self.name, {"data": json.dumps(payload, ensure_ascii=False)},
                       maxlen=self.max_len, approximate=True)

    def take_many(self, block_ms: int = 2000) -> list[tuple[str, dict]]:
        """取一批新回复；block_ms 毫秒内没有就返回空列表。

        一次会把到手的全取走：XREADGROUP 读到的每一条都算"已派发"，如果只处理其中一条，
        其余的会卡在"已派发未确认"里，不会再被读到。
        """
        response = self.conn.xreadgroup(
            "reply_service", "reply_0", {self.name: ">"}, count=20, block=block_ms
        )
        if not response:
            return []
        return _parse_entries(response[0][1])

    def take_over_pending(self) -> list[tuple[str, dict]]:
        response = self.conn.xautoclaim(
            self.name, "reply_service", "reply_0", min_idle_time=0, start_id="0-0", count=50
        )
        return _parse_entries(response[1])

    def ack(self, message_id: str) -> None:
        self.conn.xack(self.name, "reply_service", message_id)


def _parse_entries(entries: list) -> list[tuple[str, dict]]:
    """[(消息 id, {字段: 值}), ...] → [(消息 id, 解析后的字典), ...]"""
    return [(message_id, json.loads(fields["data"])) for message_id, fields in entries]


def _first_entry(response) -> tuple[str, dict] | None:
    """xreadgroup 的返回值 → 第一条 (消息 id, 字典)，没有就 None。"""
    if not response:
        return None
    _, entries = response[0]
    parsed = _parse_entries(entries)
    return parsed[0] if parsed else None
