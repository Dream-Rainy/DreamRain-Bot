import React from "react";
import { Tag, Tooltip } from "antd";
import type { DataSourceMeta } from "../api/client";

function formatClock(iso: string | null): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleTimeString("zh-CN", {
    timeZone: "Asia/Shanghai",
    hour12: false,
  });
}

export const SnapshotStatusTag: React.FC<{ meta: DataSourceMeta | null }> = ({ meta }) => {
  if (!meta || !meta.source) return null;
  const clock = formatClock(meta.updatedAt);
  if (meta.stale || meta.source === "stale-snapshot") {
    return (
      <Tooltip title="Bot 暂时不可达或响应超时，当前展示本地缓存快照，点击刷新可重试回源">
        <Tag color="warning" style={{ margin: 0 }}>
          离线快照{clock ? ` · ${clock}` : ""}
        </Tag>
      </Tooltip>
    );
  }
  if (meta.source === "snapshot") {
    return (
      <Tooltip title="由 Bot 推送至管理后台本地直读，点击刷新可强制向 Bot 拉取最新数据">
        <Tag color="blue" style={{ margin: 0 }}>
          本地快照{clock ? ` · ${clock}` : ""}
        </Tag>
      </Tooltip>
    );
  }
  return (
    <Tooltip title="已从 Bot 实时拉取并更新本地快照">
      <Tag color="success" style={{ margin: 0 }}>
        实时同步{clock ? ` · ${clock}` : ""}
      </Tag>
    </Tooltip>
  );
};
