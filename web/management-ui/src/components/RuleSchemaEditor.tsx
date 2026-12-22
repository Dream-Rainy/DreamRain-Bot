import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Col,
  Collapse,
  Empty,
  Input,
  InputNumber,
  Row,
  Segmented,
  Select,
  Space,
  Spin,
  Switch,
  Typography,
} from "antd";
import {
  ArrowDownOutlined,
  ArrowUpOutlined,
  CodeOutlined,
  DeleteOutlined,
  FormOutlined,
  PlusOutlined,
} from "@ant-design/icons";

const { Text } = Typography;

const SCHEMA_LABELS: Record<string, string> = {
  schema_version: "规则版本",
  participation: "参赛模式",
  games: "游戏列表",
  tracks: "赛道列表",
  stages: "赛程阶段",
  leaderboards: "榜单配置",
  mode: "模式",
  team_min_size: "队伍最少人数",
  team_max_size: "队伍最多人数",
  self_register: "允许自主报名",
  self_team_manage: "允许自主组队",
  game_id: "游戏 ID",
  name: "名称",
  provider_game_code: "拉分平台游戏代号",
  weight: "权重",
  input_fields: "输入字段",
  scoring: "计分规则",
  key: "字段键名",
  label: "显示名称",
  field_type: "字段类型",
  required: "必填",
  options: "枚举选项",
  min_value: "最小值",
  max_value: "最大值",
  components: "计分组件",
  total_formula: "总分公式",
  tie_metrics: "破平指标映射",
  kind: "计算类型",
  source_field: "来源字段",
  mapping: "查表映射",
  rules: "分段规则",
  default: "默认值",
  offset: "偏移量",
  factor: "系数",
  clamp_min: "下限截断",
  clamp_max: "上限截断",
  precision: "保留小数位",
  expression: "公式表达式",
  min: "区间下界",
  min_inclusive: "含下界",
  max: "区间上界",
  max_inclusive: "含上界",
  value: "分值",
  track_id: "赛道 ID",
  allowed_game_ids: "允许游戏 ID",
  stage_id: "阶段 ID",
  order: "排序序号",
  status: "阶段状态",
  start_time: "开始时间",
  end_time: "结束时间",
  game_selection: "选游规则",
  min_games: "最少选游数",
  max_games: "最多选游数",
  allow_change_after_submit: "首录后允许改选",
  duplicate_games_allowed: "允许重复选游",
  submission_policy: "提交配额策略",
  quota_mode: "配额模式",
  quota_scope: "配额范围",
  max_count: "最大次数",
  require_higher_score: "要求高于历史分",
  track_pools: "赛道曲库映射",
  task_aggregation: "课题聚合",
  game_aggregation: "游戏聚合",
  top_n: "取前 N 项",
  sync_policies: "自动同步策略",
  provider_id: "同步 Provider ID",
  auto_sync_enabled: "启用自动同步",
  schedule_kind: "调度方式",
  interval_minutes: "间隔分钟数",
  cron_expr: "Cron 表达式",
  task_id: "课题 ID",
  title: "标题",
  subtitle: "副标题",
  jacket_url: "曲绘 URL",
  chart_ref: "谱面引用",
  game_code: "平台游戏代号",
  song_id: "歌曲 ID",
  chart_type: "谱面类型",
  level_index: "难度索引",
  input_fields_override: "覆盖输入字段",
  scoring_override: "覆盖计分规则",
  leaderboard_id: "榜单 ID",
  subject: "榜单对象",
  stage_ids: "统计阶段 ID",
  team_aggregation: "团队聚合方式",
  top_k: "取前 K 名成员",
  formula: "聚合公式",
  sort_keys: "排序键列表",
  field: "排序字段",
  cutoff: "晋级线设置",
  rank: "晋级名次",
};

function cloneJson<T>(value: T): T {
  return value === undefined ? value : JSON.parse(JSON.stringify(value));
}

function resolveRef(rootSchema: any, ref?: string): any {
  if (typeof ref !== "string" || !ref.startsWith("#/")) return null;
  let current = rootSchema;
  for (const part of ref.slice(2).split("/")) {
    if (!current || typeof current !== "object") return null;
    current = current[part.replace(/~1/g, "/").replace(/~0/g, "~")];
  }
  return current && typeof current === "object" ? current : null;
}

function resolveSchema(rootSchema: any, raw: any) {
  let node = raw && typeof raw === "object" ? raw : {};
  let nullable = false;
  const meta = { title: node.title, default: node.default };
  if (Array.isArray(node.anyOf)) {
    const nonNull = node.anyOf.filter((item: any) => item?.type !== "null");
    if (nonNull.length !== node.anyOf.length) nullable = true;
    if (nonNull.length > 0) node = nonNull[0];
  }
  if (node.$ref) {
    const target = resolveRef(rootSchema, node.$ref);
    if (target) node = { ...target, ...node, $ref: undefined };
  }
  return {
    schema: node,
    nullable,
    title: meta.title || node.title || "",
    defaultValue: meta.default !== undefined ? meta.default : node.default,
  };
}

function isComplex(rootSchema: any, raw: any): boolean {
  const { schema } = resolveSchema(rootSchema, raw);
  return schema.type === "object" || schema.type === "array";
}

function defaultForSchema(rootSchema: any, raw: any, materializeNull = false): any {
  const { schema, nullable, defaultValue } = resolveSchema(rootSchema, raw);
  if (Object.prototype.hasOwnProperty.call(schema, "const")) return cloneJson(schema.const);
  if (!materializeNull && nullable && (defaultValue === null || defaultValue === undefined)) {
    return null;
  }
  if (defaultValue !== undefined && (defaultValue !== null || !materializeNull)) {
    return cloneJson(defaultValue);
  }
  if (Array.isArray(schema.enum) && schema.enum.length > 0) return schema.enum[0];
  if (schema.type === "boolean") return false;
  if (schema.type === "integer" || schema.type === "number") {
    return schema.minimum !== undefined ? schema.minimum : 0;
  }
  if (schema.type === "string") return "";
  if (schema.type === "array") {
    const count = Number(schema.minItems) || 0;
    const out: any[] = [];
    for (let i = 0; i < count; i++) {
      out.push(defaultForSchema(rootSchema, schema.items || {}, true));
    }
    return out;
  }
  if (schema.type === "object") {
    if (schema.properties) {
      const req = new Set<string>(schema.required || []);
      const obj: Record<string, any> = {};
      for (const [k, prop] of Object.entries(schema.properties)) {
        obj[k] = defaultForSchema(rootSchema, prop, req.has(k));
      }
      return obj;
    }
    return {};
  }
  return null;
}

function labelFor(key: string, title?: string): string {
  return SCHEMA_LABELS[key] || title || key || "";
}

function itemSummary(value: any, index: number): string {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    const primary = value.name || value.title || value.label || "";
    const id =
      value.game_id ||
      value.stage_id ||
      value.track_id ||
      value.task_id ||
      value.leaderboard_id ||
      value.key ||
      value.field ||
      value.provider_id ||
      "";
    if (primary && id && primary !== id) return `#${index + 1} · ${primary} (${id})`;
    if (primary || id) return `#${index + 1} · ${primary || id}`;
  }
  return `#${index + 1}`;
}

interface NodeProps {
  rootSchema: any;
  rawSchema: any;
  value: any;
  onChange: (next: any) => void;
  keyName?: string;
  depth?: number;
  labelText?: string | null;
  required?: boolean;
  forceNonNull?: boolean;
}

const SchemaFieldNode: React.FC<NodeProps> = ({
  rootSchema,
  rawSchema,
  value,
  onChange,
  keyName = "",
  depth = 0,
  labelText = null,
  required = false,
  forceNonNull = false,
}) => {
  const resolved = resolveSchema(rootSchema, rawSchema);
  const { schema } = resolved;
  const nullable = forceNonNull ? false : resolved.nullable;
  const title = labelText !== null ? labelText : labelFor(keyName, resolved.title);
  const label = title ? (required ? `${title} *` : title) : "";

  const wrapField = (control: React.ReactNode) =>
    label ? (
      <div>
        <Text type="secondary" style={{ display: "block", fontSize: 12, marginBottom: 4 }}>
          {label}
        </Text>
        {control}
      </div>
    ) : (
      <>{control}</>
    );

  if (Object.prototype.hasOwnProperty.call(schema, "const")) {
    return wrapField(<Input disabled value={String(schema.const)} />);
  }

  if (nullable && (schema.type === "object" || schema.type === "array")) {
    const enabled = value !== null && value !== undefined;
    return (
      <Card size="small" style={{ borderStyle: "dashed", background: "#fafcff" }}>
        <Space direction="vertical" size={10} style={{ width: "100%" }}>
          <Checkbox
            checked={enabled}
            onChange={(e) => {
              onChange(
                e.target.checked ? defaultForSchema(rootSchema, rawSchema, true) : null,
              );
            }}
          >
            启用 {label || keyName}
          </Checkbox>
          {enabled ? (
            <SchemaFieldNode
              rootSchema={rootSchema}
              rawSchema={rawSchema}
              value={value}
              onChange={onChange}
              keyName={keyName}
              depth={depth + 1}
              labelText=""
              forceNonNull
            />
          ) : null}
        </Space>
      </Card>
    );
  }

  if (Array.isArray(schema.enum)) {
    const options = [
      ...(nullable ? [{ value: "__NULL__", label: "（未设置）" }] : []),
      ...schema.enum.map((opt: any) => ({ value: String(opt), label: String(opt) })),
    ];
    return wrapField(
      <Select
        style={{ width: "100%" }}
        value={value == null ? (nullable ? "__NULL__" : undefined) : String(value)}
        onChange={(v) => onChange(nullable && v === "__NULL__" ? null : v)}
        options={options}
      />,
    );
  }

  if (schema.type === "boolean") {
    return (
      <Space style={{ paddingTop: 20 }}>
        <Switch checked={Boolean(value)} onChange={onChange} />
        <Text>{label || keyName}</Text>
      </Space>
    );
  }

  if (schema.type === "integer" || schema.type === "number") {
    return wrapField(
      <InputNumber
        style={{ width: "100%" }}
        precision={schema.type === "integer" ? 0 : undefined}
        min={schema.minimum}
        placeholder={nullable ? "留空表示未设置" : undefined}
        value={value === "" || value === undefined ? null : value}
        onChange={(next) => {
          if (next === null || next === undefined) {
            onChange(nullable ? null : "");
          } else {
            onChange(schema.type === "integer" ? Math.trunc(Number(next)) : Number(next));
          }
        }}
      />,
    );
  }

  if (schema.type === "string") {
    return wrapField(
      <Input
        value={value == null ? "" : String(value)}
        placeholder={
          schema.format === "date-time"
            ? "ISO 时间，如 2026-12-31T23:59:59+08:00"
            : nullable
              ? "留空表示未设置"
              : undefined
        }
        onChange={(e) => onChange(nullable && e.target.value === "" ? null : e.target.value)}
      />,
    );
  }

  if (schema.type === "array") {
    const itemSchema = schema.items || {};
    const primitiveItem = !isComplex(rootSchema, itemSchema);
    const listVal: any[] = Array.isArray(value) ? value : [];

    const updateList = (next: any[]) => onChange([...next]);
    const move = (idx: number, delta: number) => {
      const target = idx + delta;
      if (target < 0 || target >= listVal.length) return;
      const copy = [...listVal];
      [copy[idx], copy[target]] = [copy[target], copy[idx]];
      updateList(copy);
    };

    const body = (
      <Space direction="vertical" size={10} style={{ width: "100%" }}>
        {!listVal.length ? (
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无条目" />
        ) : primitiveItem ? (
          listVal.map((item, idx) => (
            <Space key={idx} style={{ width: "100%" }}>
              <div style={{ flex: 1, minWidth: 200 }}>
                <SchemaFieldNode
                  rootSchema={rootSchema}
                  rawSchema={itemSchema}
                  value={item}
                  onChange={(nextItem) => {
                    const copy = [...listVal];
                    copy[idx] = nextItem;
                    updateList(copy);
                  }}
                  depth={depth + 1}
                  labelText=""
                />
              </div>
              <Button
                size="small"
                icon={<ArrowUpOutlined />}
                disabled={idx === 0}
                onClick={() => move(idx, -1)}
              />
              <Button
                size="small"
                icon={<ArrowDownOutlined />}
                disabled={idx === listVal.length - 1}
                onClick={() => move(idx, 1)}
              />
              <Button
                size="small"
                danger
                icon={<DeleteOutlined />}
                onClick={() => updateList(listVal.filter((_, i) => i !== idx))}
              />
            </Space>
          ))
        ) : (
          <Collapse
            size="small"
            defaultActiveKey={depth < 2 ? ["0"] : []}
            items={listVal.map((item, idx) => ({
              key: String(idx),
              label: itemSummary(item, idx),
              extra: (
                <Space size={4} onClick={(e) => e.stopPropagation()}>
                  <Button
                    size="small"
                    type="text"
                    icon={<ArrowUpOutlined />}
                    disabled={idx === 0}
                    onClick={() => move(idx, -1)}
                  />
                  <Button
                    size="small"
                    type="text"
                    icon={<ArrowDownOutlined />}
                    disabled={idx === listVal.length - 1}
                    onClick={() => move(idx, 1)}
                  />
                  <Button
                    size="small"
                    type="text"
                    danger
                    icon={<DeleteOutlined />}
                    onClick={() => updateList(listVal.filter((_, i) => i !== idx))}
                  />
                </Space>
              ),
              children: (
                <SchemaFieldNode
                  rootSchema={rootSchema}
                  rawSchema={itemSchema}
                  value={item}
                  onChange={(nextItem) => {
                    const copy = [...listVal];
                    copy[idx] = nextItem;
                    updateList(copy);
                  }}
                  depth={depth + 1}
                  labelText=""
                />
              ),
            }))}
          />
        )}
        <Button
          type="dashed"
          icon={<PlusOutlined />}
          onClick={() =>
            updateList([...listVal, defaultForSchema(rootSchema, itemSchema, true)])
          }
        >
          添加条目
        </Button>
      </Space>
    );

    if (!label) return body;
    return (
      <Collapse
        size="small"
        defaultActiveKey={depth < 2 ? ["section"] : []}
        items={[
          {
            key: "section",
            label: `${label}（${listVal.length} 项）`,
            children: body,
          },
        ]}
      />
    );
  }

  if (schema.type === "object" && schema.properties) {
    const objVal =
      value && typeof value === "object" && !Array.isArray(value)
        ? value
        : defaultForSchema(rootSchema, rawSchema, true);
    const reqSet = new Set<string>(schema.required || []);
    const entries = Object.entries<any>(schema.properties);
    const simpleEntries = entries.filter(([, prop]) => !isComplex(rootSchema, prop));
    const complexEntries = entries.filter(([, prop]) => isComplex(rootSchema, prop));

    const body = (
      <Space direction="vertical" size={12} style={{ width: "100%" }}>
        {simpleEntries.length > 0 ? (
          <Row gutter={[12, 12]}>
            {simpleEntries.map(([propKey, propSchema]) => (
              <Col xs={24} sm={12} md={8} key={propKey}>
                <SchemaFieldNode
                  rootSchema={rootSchema}
                  rawSchema={propSchema}
                  value={
                    Object.prototype.hasOwnProperty.call(objVal, propKey)
                      ? objVal[propKey]
                      : defaultForSchema(rootSchema, propSchema, reqSet.has(propKey))
                  }
                  onChange={(nextVal) => onChange({ ...objVal, [propKey]: nextVal })}
                  keyName={propKey}
                  depth={depth + 1}
                  required={reqSet.has(propKey)}
                />
              </Col>
            ))}
          </Row>
        ) : null}
        {complexEntries.map(([propKey, propSchema]) => (
          <SchemaFieldNode
            key={propKey}
            rootSchema={rootSchema}
            rawSchema={propSchema}
            value={
              Object.prototype.hasOwnProperty.call(objVal, propKey)
                ? objVal[propKey]
                : defaultForSchema(rootSchema, propSchema, reqSet.has(propKey))
            }
            onChange={(nextVal) => onChange({ ...objVal, [propKey]: nextVal })}
            keyName={propKey}
            depth={depth + 1}
            required={reqSet.has(propKey)}
          />
        ))}
      </Space>
    );

    if (depth === 0 || !label) return body;
    return (
      <Collapse
        size="small"
        defaultActiveKey={depth < 2 ? ["obj"] : []}
        items={[{ key: "obj", label, children: body }]}
      />
    );
  }

  if (schema.type === "object") {
    const valSchema =
      schema.additionalProperties && typeof schema.additionalProperties === "object"
        ? schema.additionalProperties
        : { type: "string" };
    const primitiveVal = !isComplex(rootSchema, valSchema);
    const mapVal =
      value && typeof value === "object" && !Array.isArray(value) ? value : {};
    const entries = Object.entries<any>(mapVal);

    const commit = (pairs: [string, any][]) => {
      const rebuilt: Record<string, any> = {};
      for (const [k, v] of pairs) {
        if (k) rebuilt[k] = v;
      }
      onChange(rebuilt);
    };

    const body = (
      <Space direction="vertical" size={10} style={{ width: "100%" }}>
        {!entries.length ? (
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无映射项" />
        ) : primitiveVal ? (
          entries.map(([entryKey, entryVal], idx) => (
            <Row key={idx} gutter={8} align="middle">
              <Col xs={9} sm={7}>
                <Input
                  value={entryKey}
                  placeholder="键名"
                  onChange={(e) => {
                    const nextPairs: [string, any][] = entries.map(([k, v], i) =>
                      i === idx ? [e.target.value, v] : [k, v],
                    );
                    commit(nextPairs);
                  }}
                />
              </Col>
              <Col xs={12} sm={14}>
                <SchemaFieldNode
                  rootSchema={rootSchema}
                  rawSchema={valSchema}
                  value={entryVal}
                  onChange={(nextVal) => {
                    const nextPairs: [string, any][] = entries.map(([k, v], i) =>
                      i === idx ? [k, nextVal] : [k, v],
                    );
                    commit(nextPairs);
                  }}
                  depth={depth + 1}
                  labelText=""
                />
              </Col>
              <Col xs={3}>
                <Button
                  size="small"
                  danger
                  icon={<DeleteOutlined />}
                  onClick={() => commit(entries.filter((_, i) => i !== idx))}
                />
              </Col>
            </Row>
          ))
        ) : (
          <Collapse
            size="small"
            defaultActiveKey={depth < 2 ? ["0"] : []}
            items={entries.map(([entryKey, entryVal], idx) => ({
              key: String(idx),
              label: entryKey || `#${idx + 1}（未命名键）`,
              extra: (
                <Button
                  size="small"
                  type="text"
                  danger
                  icon={<DeleteOutlined />}
                  onClick={(e) => {
                    e.stopPropagation();
                    commit(entries.filter((_, i) => i !== idx));
                  }}
                />
              ),
              children: (
                <Space direction="vertical" size={10} style={{ width: "100%" }}>
                  <div>
                    <Text type="secondary" style={{ fontSize: 12, display: "block", marginBottom: 4 }}>
                      映射键名
                    </Text>
                    <Input
                      value={entryKey}
                      onChange={(e) => {
                        const nextPairs: [string, any][] = entries.map(([k, v], i) =>
                          i === idx ? [e.target.value, v] : [k, v],
                        );
                        commit(nextPairs);
                      }}
                    />
                  </div>
                  <SchemaFieldNode
                    rootSchema={rootSchema}
                    rawSchema={valSchema}
                    value={entryVal}
                    onChange={(nextVal) => {
                      const nextPairs: [string, any][] = entries.map(([k, v], i) =>
                        i === idx ? [k, nextVal] : [k, v],
                      );
                      commit(nextPairs);
                    }}
                    depth={depth + 1}
                    labelText=""
                  />
                </Space>
              ),
            }))}
          />
        )}
        <Button
          type="dashed"
          icon={<PlusOutlined />}
          onClick={() => {
            const used = new Set(entries.map(([k]) => k));
            let seq = entries.length + 1;
            let nextKey = `key_${seq}`;
            while (used.has(nextKey)) {
              seq += 1;
              nextKey = `key_${seq}`;
            }
            commit([
              ...entries,
              [nextKey, defaultForSchema(rootSchema, valSchema, true)],
            ]);
          }}
        >
          添加映射项
        </Button>
      </Space>
    );

    if (!label) return body;
    return (
      <Collapse
        size="small"
        defaultActiveKey={depth < 2 ? ["map"] : []}
        items={[
          {
            key: "map",
            label: `${label}（${entries.length} 项）`,
            children: body,
          },
        ]}
      />
    );
  }

  return wrapField(
    <Input.TextArea
      rows={3}
      value={JSON.stringify(value ?? null, null, 2)}
      onChange={(e) => {
        try {
          onChange(JSON.parse(e.target.value));
        } catch {
          // ignore while editing
        }
      }}
    />,
  );
};

export interface RuleSchemaEditorProps {
  schema: any;
  schemaLoading?: boolean;
  schemaError?: string;
  value: any;
  onChange: (next: any) => void;
  template?: any;
}

export const RuleSchemaEditor: React.FC<RuleSchemaEditorProps> = ({
  schema,
  schemaLoading,
  schemaError,
  value,
  onChange,
  template,
}) => {
  const [mode, setMode] = useState<"form" | "json">(schemaError ? "json" : "form");
  const [jsonText, setJsonText] = useState<string>(() => JSON.stringify(value ?? {}, null, 2));
  const [jsonError, setJsonError] = useState<string>("");

  useEffect(() => {
    if (mode === "form") {
      setJsonText(JSON.stringify(value ?? {}, null, 2));
      setJsonError("");
    }
  }, [value, mode]);

  useEffect(() => {
    if (schemaError) setMode("json");
  }, [schemaError]);

  const handleModeChange = (nextMode: "form" | "json") => {
    if (nextMode === "json") {
      setJsonText(JSON.stringify(value ?? {}, null, 2));
      setJsonError("");
      setMode("json");
      return;
    }
    try {
      const parsed = JSON.parse(jsonText);
      setJsonError("");
      onChange(parsed);
      setMode("form");
    } catch {
      setJsonError("JSON 格式不正确，请修正后再切换到可视化表单。");
    }
  };

  return (
    <Space direction="vertical" size={12} style={{ width: "100%" }}>
      <Space wrap style={{ justifyContent: "space-between", width: "100%" }}>
        <Segmented
          value={mode}
          onChange={(v) => handleModeChange(v as "form" | "json")}
          options={[
            { label: "可视化表单", value: "form", icon: <FormOutlined /> },
            { label: "JSON 源码", value: "json", icon: <CodeOutlined /> },
          ]}
        />
        <Space wrap>
          {template ? (
            <Button
              onClick={() => {
                const cloned = cloneJson(template);
                onChange(cloned);
                setJsonText(JSON.stringify(cloned, null, 2));
                setJsonError("");
              }}
            >
              填入 8选3 预选赛模板
            </Button>
          ) : null}
          {mode === "json" ? (
            <Button
              onClick={() => {
                try {
                  const formatted = JSON.stringify(JSON.parse(jsonText), null, 2);
                  setJsonText(formatted);
                  setJsonError("");
                } catch {
                  setJsonError("JSON 格式不正确");
                }
              }}
            >
              格式化 JSON
            </Button>
          ) : null}
        </Space>
      </Space>

      {schemaError ? (
        <Alert
          type="warning"
          showIcon
          message={`加载规则 Schema 失败，已使用 JSON 模式：${schemaError}`}
        />
      ) : null}

      {jsonError ? <Alert type="error" showIcon message={jsonError} /> : null}

      {mode === "form" ? (
        <Spin spinning={Boolean(schemaLoading)}>
          {schema ? (
            <SchemaFieldNode
              rootSchema={schema}
              rawSchema={schema}
              value={value}
              onChange={onChange}
              depth={0}
            />
          ) : (
            <Empty description="正在等待规则 Schema 加载…" />
          )}
        </Spin>
      ) : (
        <Input.TextArea
          className="dr-mono"
          rows={18}
          value={jsonText}
          onChange={(e) => {
            const text = e.target.value;
            setJsonText(text);
            try {
              onChange(JSON.parse(text));
              setJsonError("");
            } catch {
              setJsonError("JSON 语法未完成或不正确");
            }
          }}
        />
      )}
    </Space>
  );
};
