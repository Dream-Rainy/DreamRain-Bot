"use strict";
window.mountTournament = function(root, request, profile) {
 const el=(tag,text,cls)=>{const node=document.createElement(tag);if(text!==undefined)node.textContent=String(text);if(cls)node.className=cls;return node;};
 const button=(text,fn,cls="secondary")=>{const node=el("button",text,cls);node.type="button";node.onclick=fn;return node;};
 const field=(label,node)=>{const box=el("label",label,"tournament-field");box.append(node);return box;};
 const input=(type="text",value="")=>{const node=el("input");node.type=type;node.value=value==null?"":String(value);return node;};
 const textarea=(value="")=>{const node=el("textarea");node.value=value==null?"":String(value);return node;};
 const select=(options,value)=>{const node=el("select");for(const [key,text] of options)node.append(new Option(text,String(key)));if(value!==undefined)node.value=String(value);return node;};
 const splitList=value=>String(value||"").split(/[,，\s]+/).map(item=>item.trim()).filter(Boolean);
 const safeImage=url=>typeof url==="string"&&(url.startsWith("http://")||url.startsWith("https://")||(url.startsWith("/")&&!url.startsWith("//")))?url:null;
 const tabs={overview:"总览与元数据",rules:"规则与曲库",members:"人员权限",participants:"选手与队伍",scoring:"录分与审计",rankings:"榜单与同步"};
 let rulesSchema=null,rulesSchemaPromise=null;
 const schemaLabels={
  schema_version:"规则版本",participation:"参赛模式",games:"游戏列表",tracks:"赛道列表",stages:"赛程阶段",leaderboards:"榜单配置",
  mode:"模式",team_min_size:"队伍最少人数",team_max_size:"队伍最多人数",self_register:"允许自主报名",self_team_manage:"允许自主组队",
  game_id:"游戏 ID",name:"名称",provider_game_code:"拉分平台游戏代号",weight:"权重",input_fields:"输入字段",scoring:"计分规则",
  key:"字段键名",label:"显示名称",field_type:"字段类型",required:"必填",options:"枚举选项",min_value:"最小值",max_value:"最大值",
  components:"计分组件",total_formula:"总分公式",tie_metrics:"破平指标映射",kind:"计算类型",source_field:"来源字段",mapping:"查表映射",
  rules:"分段规则",default:"默认值",offset:"偏移量",factor:"系数",clamp_min:"下限截断",clamp_max:"上限截断",precision:"保留小数位",
  expression:"公式表达式",min:"区间下界",min_inclusive:"含下界",max:"区间上界",max_inclusive:"含上界",value:"分值",
  track_id:"赛道 ID",allowed_game_ids:"允许游戏 ID",stage_id:"阶段 ID",order:"排序序号",status:"阶段状态",start_time:"开始时间",
  end_time:"结束时间",game_selection:"选游规则",min_games:"最少选游数",max_games:"最多选游数",allow_change_after_submit:"首录后允许改选",
  duplicate_games_allowed:"允许重复选游",submission_policy:"提交配额策略",quota_mode:"配额模式",quota_scope:"配额范围",
  max_count:"最大次数",require_higher_score:"要求高于历史分",track_pools:"赛道曲库映射",task_aggregation:"课题聚合",
  game_aggregation:"游戏聚合",top_n:"取前 N 项",sync_policies:"自动同步策略",provider_id:"同步 Provider ID",
  auto_sync_enabled:"启用自动同步",schedule_kind:"调度方式",interval_minutes:"间隔分钟数",cron_expr:"Cron 表达式",
  task_id:"课题 ID",title:"标题",subtitle:"副标题",jacket_url:"曲绘 URL",chart_ref:"谱面引用",game_code:"平台游戏代号",
  song_id:"歌曲 ID",chart_type:"谱面类型",level_index:"难度索引",input_fields_override:"覆盖输入字段",scoring_override:"覆盖计分规则",
  leaderboard_id:"榜单 ID",subject:"榜单对象",stage_ids:"统计阶段 ID",team_aggregation:"团队聚合方式",top_k:"取前 K 名成员",
  formula:"聚合公式",sort_keys:"排序键列表",field:"排序字段",cutoff:"晋级线设置",rank:"晋级名次"
 };
 const template={
  schema_version:1,
  participation:{mode:"individual",team_min_size:1,team_max_size:4,self_register:true,self_team_manage:true},
  games:Array.from({length:8},(_,index)=>({game_id:`g${index+1}`,name:`游戏 ${index+1}`,input_fields:[
   {key:"difficulty",label:"难度",field_type:"enum",options:["1","2","3","4"]},
   {key:"score",label:"分数",field_type:"number",min_value:0,max_value:101}
  ],scoring:{components:[
   {key:"diff_pt",label:"难度底分",kind:"lookup",source_field:"difficulty",mapping:{"1":1,"2":2,"3":3,"4":4}},
   {key:"score_pt",label:"分数底分",kind:"range_table",source_field:"score",rules:[{min:100.5,value:4},{min:100,value:3},{min:99,value:2},{min:0,value:1}]}
  ],tie_metrics:{score:"score"}}})),
  tracks:[{track_id:"default",name:"默认赛道"}],
  stages:[{stage_id:"qual",name:"预选赛",order:1,status:"active",game_selection:{min_games:3,max_games:3,allow_change_after_submit:false},
   submission_policy:{quota_mode:"updates_only",quota_scope:"participant_total",max_count:3,require_higher_score:false},
   track_pools:{default:Object.fromEntries(Array.from({length:8},(_,index)=>[`g${index+1}`,[
    {task_id:"t1",title:`游戏 ${index+1} 课题曲 1`,jacket_url:null},
    {task_id:"t2",title:`游戏 ${index+1} 课题曲 2`,jacket_url:null},
    {task_id:"t3",title:`游戏 ${index+1} 课题曲 3`,jacket_url:null}
   ]]))},
   task_aggregation:{mode:"sum"},game_aggregation:{mode:"sum"},sync_policies:{}}],
  leaderboards:[{leaderboard_id:"individual",title:"个人榜",subject:"participant",stage_ids:["qual"],sort_keys:[{field:"total_points",order:"desc"}]}]
 };
 let dead=false,generation=0,list=null,currentId=null,detail=null,view="overview",creating=false;
 let participantStage="",participantPage=0,participantData=null;
 let scoringStage="",scoringGame="",scoringTask="",scoringParticipant="",scorePage=0,scoreData=null,logPage=0,logData=null,previewResult=null,scorePanel=null,logPanel=null;
 let rankingId="",rankingData=null,syncSummary=null;
 let memberData=null;

 root.replaceChildren();root.classList.add("tournament-console");
 const selector=select([]);selector.id="tournament-select";selector.setAttribute("aria-label","选择赛事");
 const createToggle=button("+ 新建赛事",()=>{creating=!creating;if(creating)view="create";render();});
 const refresh=button("刷新",()=>loadList());
 const statusBadge=el("span","","tournament-badge");
 const permissionText=el("span","","tournament-meta");
 const toolbar=el("div","","tournament-toolbar");
 const selectorLabel=el("label","赛事");selectorLabel.htmlFor=selector.id;
 toolbar.append(selectorLabel,selector,refresh,createToggle,statusBadge,permissionText);
 const nav=el("nav","","tournament-tabs");nav.setAttribute("aria-label","赛事管理");
 for(const [id,title] of Object.entries(tabs)){
  const item=button(title,()=>{creating=false;view=id;render();});
  item.dataset.view=id;nav.append(item);
 }
 const notice=el("div","","tournament-notice");notice.hidden=true;notice.setAttribute("role","status");notice.setAttribute("aria-live","polite");
 const content=el("div","","tournament-content");
 root.append(toolbar,nav,notice,content);

 function message(text,error=false){if(dead)return;notice.textContent=text;notice.classList.toggle("error",error);notice.hidden=!text;}
 async function call(path,body){if(dead)throw new Error("页面已关闭");const data=await request(path,body);if(dead)throw new Error("页面已关闭");return data;}
 function permissions(){return detail?.permissions||[];}
 function can(permission){return permissions().includes(permission);}
 function stages(){return detail?.rule_spec?.stages||[];}
 function stageOptions(){return stages().map(stage=>[stage.stage_id,stage.name||stage.stage_id]);}
 function tracks(){return detail?.rule_spec?.tracks||[];}
 function boards(){return detail?.rule_spec?.leaderboards||[];}
 function gameById(rule,id){return (rule?.games||[]).find(game=>game.game_id===id);}
 function stageById(rule,id){return (rule?.stages||[]).find(stage=>stage.stage_id===id);}
 function taskById(rule,stageId,trackId,gameId,taskId){return stageById(rule,stageId)?.track_pools?.[trackId]?.[gameId]?.find(task=>task.task_id===taskId);}
 function card(title){const node=el("section","","tournament-card");if(title)node.append(el("h3",title));return node;}
 function table(headers){const wrap=el("div","","tournament-table"),node=el("table"),head=el("thead"),row=el("tr"),body=el("tbody");for(const title of headers)row.append(el("th",title));head.append(row);node.append(head,body);wrap.append(node);return {wrap,body};}
 function row(cells){const line=el("tr");for(const value of cells)line.append(value instanceof Node?value:el("td",value??"—"));return line;}
 function syncSelectOptions(){
  selector.replaceChildren();
  for(const item of list?.items||[])selector.append(new Option(`${item.name} · ${item.slug}`,String(item.id)));
  selector.value=currentId!=null?String(currentId):"";
 }
 function updateChrome(){
  createToggle.hidden=!(list?.can_create);
  createToggle.textContent=creating?"取消新建":"+ 新建赛事";
  statusBadge.textContent=detail?detail.status:"未选择赛事";
  statusBadge.className="tournament-badge "+String(detail?.status||"");
  permissionText.textContent=detail?`我的权限：${permissions().join(" / ")||"无"}`:"请选择赛事";
  for(const item of nav.children)item.setAttribute("aria-current",!creating&&item.dataset.view===view?"page":"false");
 }
 function clearDetail(){detail=null;currentId=null;memberData=null;participantData=null;scoreData=null;logData=null;rankingData=null;syncSummary=null;participantPage=scorePage=logPage=0;}
 async function loadList(preferred){
  try{
   const previous=preferred??currentId;
   list=await call("list");syncSelectOptions();
   if(previous!=null&&(list.items||[]).some(item=>item.id===previous))currentId=previous;
   else currentId=(list.items||[])[0]?.id??null;
   if(currentId==null){clearDetail();updateChrome();render();return;}
   selector.value=String(currentId);await loadDetail();
  }catch(error){message(error.message,true);}
 }
 async function ensureRulesSchema(){
  if(rulesSchema)return rulesSchema;
  if(!rulesSchemaPromise){
   rulesSchemaPromise=call("rules-schema").then(schema=>{rulesSchema=schema;return schema;}).catch(error=>{rulesSchemaPromise=null;throw error;});
  }
  return rulesSchemaPromise;
 }
 async function loadDetail(){
  if(currentId==null)return;
  const stamp=++generation;
  try{
   const data=await call("detail?"+new URLSearchParams({id:String(currentId)}));
   if(stamp!==generation)return;
   detail=data;
   memberData=null;participantData=null;scoreData=null;logData=null;rankingData=null;syncSummary=null;
   const first=stages()[0]?.stage_id||"";
   participantStage=stages().some(stage=>stage.stage_id===participantStage)?participantStage:first;
   scoringStage=stages().some(stage=>stage.stage_id===scoringStage)?scoringStage:first;
   rankingId=boards().some(board=>board.leaderboard_id===rankingId)?rankingId:(boards()[0]?.leaderboard_id||"");
   participantPage=scorePage=logPage=0;
   updateChrome();render();
  }catch(error){if(stamp===generation)message(error.message,true);}
 }
 function render(){
  updateChrome();content.replaceChildren();message("");
  if(creating){renderCreate();return;}
  if(!detail){
   content.append(el("p",list?.items?.length?"请选择赛事。":"暂无可管理的赛事。","tournament-empty"));
   return;
  }
  if(view==="overview")renderOverview();
  else if(view==="rules")renderRules();
  else if(view==="members")loadMembers();
  else if(view==="participants")loadParticipants();
  else if(view==="scoring")loadScoring();
  else if(view==="rankings")loadRankings();
 }

 function renderCreate(){
  const form=el("form","","tournament-card");
  const slug=input("text","");const name=input("text","");const description=textarea("");
  const visibility=select([["public","公开"],["groups","指定群"]],"public");const timezone=input("text",detail?.timezone||"Asia/Shanghai");
  const groups=input("text","");
  const ruleEditor=createRuleEditor({initialSpec:template,allowTemplate:true});
  form.append(field("短码",slug),field("名称",name),field("简介",description),field("可见性",visibility),field("允许群号（逗号分隔）",groups),field("时区",timezone),
   el("h4","赛事规则配置"),ruleEditor.node);
  const submit=el("button","创建赛事");submit.type="submit";
  const submitRow=el("div","","tournament-actions");submitRow.append(submit);form.append(submitRow);
  form.onsubmit=async event=>{
   event.preventDefault();submit.disabled=true;
   try{
    const body={slug:slug.value.trim(),name:name.value.trim(),description:description.value,visibility_mode:visibility.value,
     allowed_group_ids:splitList(groups.value),timezone:timezone.value.trim()||"Asia/Shanghai",rule_spec:ruleEditor.getSpec()};
    const created=await call("create",body);creating=false;await loadList(created.id);message("赛事已创建。");
   }catch(error){message(error.message,true);}
   finally{if(submit.isConnected)submit.disabled=false;}
  };
  content.append(form);
 }

 function renderOverview(){
  const form=el("form","","tournament-card");
  const name=input("text",detail.name);const description=textarea(detail.description||"");
  const status=select([["draft","草稿"],["registration","报名中"],["active","进行中"],["frozen","冻结"],["archived","已归档"]],detail.status);
  const visibility=select([["public","公开"],["groups","指定群"]],detail.visibility_mode);
  const groups=input("text",(detail.allowed_group_ids||[]).join(", "));const timezone=input("text",detail.timezone);
  form.append(field("名称",name),field("简介",description),field("状态",status),field("可见性",visibility),field("允许群号",groups),field("时区",timezone));
  const submit=el("button","保存元数据");submit.type="submit";form.append(submit);
  form.onsubmit=async event=>{
   event.preventDefault();submit.disabled=true;
   try{
    const updated=await call("update-meta",{id:detail.id,expected_version:detail.rule_version,name:name.value.trim(),description:description.value,
     status:status.value,visibility_mode:visibility.value,allowed_group_ids:splitList(groups.value),timezone:timezone.value.trim()});
    detail=updated;await loadList(updated.id);message("元数据已保存。");
   }catch(error){message(error.message,true);}
   finally{if(submit.isConnected)submit.disabled=false;}
  };
  const recalc=card("全量重算");const stage=select(stageOptions(),stages()[0]?.stage_id);
  const run=button("重算阶段",async()=>{run.disabled=true;try{const result=await call("recalculate",{id:detail.id,stage_id:stage.value});message(`重算完成：更新 ${result.updated_count}，未变 ${result.unchanged_count}，跳过 ${result.skipped_count}。`);}catch(error){message(error.message,true);}finally{if(run.isConnected)run.disabled=false;}});
  recalc.append(field("阶段",stage),run);
  const meta=card("基本信息");
  meta.append(el("p",`短码：${detail.slug} · 版本：${detail.rule_version} · 创建者：${detail.created_by}`,"tournament-meta"),
   el("p",`更新时间：${detail.updated_at||"—"}`,"tournament-meta"));
  content.append(meta,form,recalc);
 }

 function renderRuleOverview(spec){
  const wrap=el("div","","tournament-rule-overview");
  for(const track of spec.tracks||[]){
   const block=card(`赛道：${track.name||track.track_id}`);
   for(const stage of spec.stages||[]){
    const pool=stage.track_pools?.[track.track_id];if(!pool)continue;
    block.append(el("h4",`${stage.name||stage.stage_id} · ${stage.stage_id}`));
    for(const [gameId,tasks] of Object.entries(pool)){
     const game=gameById(spec,gameId);
     const gameBlock=el("div","","tournament-game");
     gameBlock.append(el("strong",game?.name||gameId));
     for(const task of tasks){
      const taskNode=el("div","","tournament-task");
      const jacket=safeImage(task.jacket_url);
      if(jacket){const image=el("img");image.src=jacket;image.alt=task.title||task.task_id;image.loading="lazy";taskNode.append(image);}
      taskNode.append(el("span",`${task.title||task.task_id} · ${task.task_id}`));
      gameBlock.append(taskNode);
     }
     block.append(gameBlock);
    }
   }
   wrap.append(block);
  }
  return wrap;
 }

 function cloneJson(value){return value===undefined?undefined:JSON.parse(JSON.stringify(value));}

 function resolveRef(rootSchema,ref){
  if(typeof ref!=="string"||!ref.startsWith("#/"))return null;
  let current=rootSchema;
  for(const part of ref.slice(2).split("/")){
   if(!current||typeof current!=="object")return null;
   current=current[part.replace(/~1/g,"/").replace(/~0/g,"~")];
  }
  return current&&typeof current==="object"?current:null;
 }

 function resolveSchema(rootSchema,raw){
  let node=raw&&typeof raw==="object"?raw:{};
  let nullable=false;
  const meta={title:node.title,default:node.default,description:node.description};
  if(Array.isArray(node.anyOf)){
   const nonNull=node.anyOf.filter(item=>item?.type!=="null");
   if(nonNull.length!==node.anyOf.length)nullable=true;
   if(nonNull.length>0)node=nonNull[0];
  }
  if(node.$ref){
   const target=resolveRef(rootSchema,node.$ref);
   if(target)node={...target,...node,$ref:undefined};
  }
  return {
   schema:node,
   nullable,
   title:meta.title||node.title||"",
   defaultValue:meta.default!==undefined?meta.default:node.default,
   description:meta.description||node.description||""
  };
 }

 function labelFor(key,title){return schemaLabels[key]||title||key||"";}

 function isComplexSchema(rootSchema,raw){
  const {schema}=resolveSchema(rootSchema,raw);
  return schema.type==="object"||schema.type==="array";
 }

 function defaultForSchema(rootSchema,raw,materializeNull=false){
  const {schema,nullable,defaultValue}=resolveSchema(rootSchema,raw);
  if(Object.prototype.hasOwnProperty.call(schema,"const"))return cloneJson(schema.const);
  if(!materializeNull&&nullable&&(defaultValue===null||defaultValue===undefined))return null;
  if(defaultValue!==undefined&&(defaultValue!==null||!materializeNull))return cloneJson(defaultValue);
  if(Array.isArray(schema.enum)&&schema.enum.length>0)return schema.enum[0];
  if(schema.type==="boolean")return false;
  if(schema.type==="integer"||schema.type==="number")return schema.minimum!==undefined?schema.minimum:0;
  if(schema.type==="string")return "";
  if(schema.type==="array"){
   const count=Number(schema.minItems)||0;
   const items=[];
   for(let i=0;i<count;i++)items.push(defaultForSchema(rootSchema,schema.items||{},true));
   return items;
  }
  if(schema.type==="object"){
   if(schema.properties){
    const required=new Set(schema.required||[]);
    const obj={};
    for(const [propKey,propSchema] of Object.entries(schema.properties)){
     obj[propKey]=defaultForSchema(rootSchema,propSchema,required.has(propKey));
    }
    return obj;
   }
   return {};
  }
  return null;
 }

 function itemSummary(value,index){
  if(value&&typeof value==="object"&&!Array.isArray(value)){
   const primary=value.name||value.title||value.label||"";
   const id=value.game_id||value.stage_id||value.track_id||value.task_id||value.leaderboard_id||value.key||value.field||value.provider_id||"";
   if(primary&&id&&primary!==id)return `#${index+1} · ${primary} (${id})`;
   if(primary||id)return `#${index+1} · ${primary||id}`;
   return `#${index+1}`;
  }
  if(value===null||value===undefined||value==="")return `#${index+1} · （空）`;
  return `#${index+1} · ${String(value)}`;
 }

 function renderSchemaNode(rootSchema,rawSchema,value,onChange,opts={}){
  const {keyName="",depth=0,labelText=null,required=false,forceNonNull=false}=opts;
  const resolved=resolveSchema(rootSchema,rawSchema);
  const {schema}=resolved;
  const nullable=forceNonNull?false:resolved.nullable;
  const title=labelText!==null?labelText:labelFor(keyName,resolved.title);
  const labelWithMark=title?(required?`${title} *`:title):"";

  if(Object.prototype.hasOwnProperty.call(schema,"const")){
   const ctrl=input("text",String(schema.const));
   ctrl.disabled=true;
   if(value!==schema.const)onChange(cloneJson(schema.const));
   return labelWithMark?field(labelWithMark,ctrl):ctrl;
  }

  if(nullable&&(schema.type==="object"||schema.type==="array")){
   const box=el("div","","tournament-schema-nullable");
   const toggleLabel=el("label","","tournament-schema-check");
   const toggle=input("checkbox");
   let current=value===undefined?null:value;
   toggle.checked=current!==null;
   toggleLabel.append(toggle,el("span",`启用 ${labelWithMark||keyName}`));
   const body=el("div","","tournament-schema-nullable-body");
   function drawNullable(){
    body.replaceChildren();
    if(current!==null){
     body.append(renderSchemaNode(rootSchema,rawSchema,current,next=>{current=next;onChange(current);},{
      keyName,depth:depth+1,labelText:"",forceNonNull:true
     }));
    }
   }
   toggle.onchange=()=>{
    current=toggle.checked?defaultForSchema(rootSchema,rawSchema,true):null;
    onChange(current);
    drawNullable();
   };
   drawNullable();
   box.append(toggleLabel,body);
   return box;
  }

  if(Array.isArray(schema.enum)){
   const options=[];
   if(nullable)options.push(["","（未设置）"]);
   for(const item of schema.enum)options.push([String(item),String(item)]);
   const ctrl=select(options,value==null?"":String(value));
   ctrl.onchange=()=>{onChange(nullable&&ctrl.value===""?null:ctrl.value);};
   return labelWithMark?field(labelWithMark,ctrl):ctrl;
  }

  if(schema.type==="boolean"){
   const wrap=el("label","","tournament-schema-check");
   const ctrl=input("checkbox");
   ctrl.checked=Boolean(value);
   ctrl.onchange=()=>{onChange(ctrl.checked);};
   wrap.append(ctrl,el("span",labelWithMark||keyName));
   return wrap;
  }

  if(schema.type==="integer"||schema.type==="number"){
   const ctrl=input("number",value==null?"":String(value));
   ctrl.step=schema.type==="integer"?"1":"any";
   if(schema.minimum!==undefined)ctrl.min=String(schema.minimum);
   if(nullable)ctrl.placeholder="留空表示未设置";
   ctrl.oninput=()=>{
    const text=ctrl.value.trim();
    if(text===""){onChange(nullable?null:"");return;}
    const parsed=Number(text);
    if(!Number.isFinite(parsed)){onChange(text);return;}
    onChange(schema.type==="integer"?Math.trunc(parsed):parsed);
   };
   return labelWithMark?field(labelWithMark,ctrl):ctrl;
  }

  if(schema.type==="string"){
   const ctrl=input("text",value==null?"":String(value));
   if(schema.format==="date-time")ctrl.placeholder="ISO 时间，如 2026-12-31T23:59:59+08:00";
   else if(nullable)ctrl.placeholder="留空表示未设置";
   if(schema.pattern)ctrl.pattern=schema.pattern;
   ctrl.oninput=()=>{onChange(nullable&&ctrl.value===""?null:ctrl.value);};
   return labelWithMark?field(labelWithMark,ctrl):ctrl;
  }

  if(schema.type==="array"){
   const itemSchema=schema.items||{};
   const primitiveItem=!isComplexSchema(rootSchema,itemSchema);
   const listVal=Array.isArray(value)?value:[];
   if(!Array.isArray(value))onChange(listVal);
   const body=el("div","","tournament-schema-body");
   const listHost=el("div","","tournament-schema-list");
   let summaryText=null;
   let openIndex=-1;
   function updateCount(){
    if(summaryText)summaryText.textContent=`${labelWithMark||"列表"}（${listVal.length} 项）`;
   }
   function drawList(){
    listHost.replaceChildren();
    updateCount();
    if(!listVal.length){
     listHost.append(el("p","暂无条目。","tournament-meta"));
     return;
    }
    listVal.forEach((item,index)=>{
     const moveUp=button("↑",event=>{
      event.preventDefault();event.stopPropagation();
      if(index===0)return;
      [listVal[index-1],listVal[index]]=[listVal[index],listVal[index-1]];
      openIndex=index-1;onChange(listVal);drawList();
     });
     moveUp.disabled=index===0;
     const moveDown=button("↓",event=>{
      event.preventDefault();event.stopPropagation();
      if(index>=listVal.length-1)return;
      [listVal[index],listVal[index+1]]=[listVal[index+1],listVal[index]];
      openIndex=index+1;onChange(listVal);drawList();
     });
     moveDown.disabled=index>=listVal.length-1;
     const remove=button("删除",event=>{
      event.preventDefault();event.stopPropagation();
      listVal.splice(index,1);openIndex=-1;onChange(listVal);drawList();
     });
     if(primitiveItem){
      const rowBox=el("div","","tournament-schema-row");
      const ctrlWrap=el("div","","tournament-schema-row-control");
      ctrlWrap.append(renderSchemaNode(rootSchema,itemSchema,item,next=>{listVal[index]=next;onChange(listVal);},{depth:depth+1,labelText:""}));
      const actions=el("div","","tournament-schema-row-actions");
      actions.append(moveUp,moveDown,remove);
      rowBox.append(ctrlWrap,actions);
      listHost.append(rowBox);
      return;
     }
     const itemDetails=el("details","","tournament-schema-item");
     if(index===openIndex||(openIndex===-1&&index===0&&depth<2))itemDetails.open=true;
     const itemSum=el("summary","","tournament-schema-item-summary");
     const sumTitle=el("span",itemSummary(item,index));
     const actions=el("span","","tournament-schema-row-actions");
     actions.append(moveUp,moveDown,remove);
     itemSum.append(sumTitle,actions);
     const itemBody=el("div","","tournament-schema-body");
     itemBody.append(renderSchemaNode(rootSchema,itemSchema,item,next=>{
      listVal[index]=next;
      sumTitle.textContent=itemSummary(next,index);
      onChange(listVal);
     },{depth:depth+1,labelText:""}));
     itemDetails.append(itemSum,itemBody);
     listHost.append(itemDetails);
    });
   }
   const addBtn=button("+ 添加条目",()=>{
    listVal.push(defaultForSchema(rootSchema,itemSchema,true));
    openIndex=listVal.length-1;
    onChange(listVal);
    drawList();
   });
   const footer=el("div","","tournament-actions");footer.append(addBtn);
   body.append(listHost,footer);
   if(!labelWithMark){drawList();return body;}
   const section=el("details","","tournament-schema-section");
   if(depth<2)section.open=true;
   const sum=el("summary");summaryText=el("span");sum.append(summaryText);
   section.append(sum,body);
   drawList();
   return section;
  }

  if(schema.type==="object"&&schema.properties){
   const objVal=value&&typeof value==="object"&&!Array.isArray(value)?value:defaultForSchema(rootSchema,rawSchema,true);
   if(objVal!==value)onChange(objVal);
   const requiredSet=new Set(schema.required||[]);
   const body=el("div","",depth===0?"tournament-schema-root":"tournament-schema-body");
   const simpleGrid=el("div","","tournament-grid");
   const complexNodes=[];
   for(const [propKey,propSchema] of Object.entries(schema.properties)){
    const propVal=Object.prototype.hasOwnProperty.call(objVal,propKey)?objVal[propKey]:defaultForSchema(rootSchema,propSchema,requiredSet.has(propKey));
    if(!Object.prototype.hasOwnProperty.call(objVal,propKey))objVal[propKey]=propVal;
    const node=renderSchemaNode(rootSchema,propSchema,propVal,next=>{objVal[propKey]=next;onChange(objVal);},{
     keyName:propKey,depth:depth+1,required:requiredSet.has(propKey)
    });
    if(isComplexSchema(rootSchema,propSchema))complexNodes.push(node);
    else simpleGrid.append(node);
   }
   if(simpleGrid.childElementCount>0)body.append(simpleGrid);
   for(const node of complexNodes)body.append(node);
   if(depth===0||!labelWithMark)return body;
   const section=el("details","","tournament-schema-section");
   if(depth<2)section.open=true;
   section.append(el("summary",labelWithMark),body);
   return section;
  }

  if(schema.type==="object"){
   const valueSchema=schema.additionalProperties&&typeof schema.additionalProperties==="object"?schema.additionalProperties:{type:"string"};
   const primitiveVal=!isComplexSchema(rootSchema,valueSchema);
   const mapVal=value&&typeof value==="object"&&!Array.isArray(value)?value:{};
   let entries=Object.entries(mapVal).map(([entryKey,entryVal])=>({key:entryKey,val:entryVal}));
   const body=el("div","","tournament-schema-body");
   const entriesHost=el("div","","tournament-schema-list");
   let summaryText=null;
   let openIndex=-1;
   function commitMap(){
    const rebuilt={};
    for(const item of entries){
     const cleanKey=String(item.key);
     if(cleanKey==="")continue;
     rebuilt[cleanKey]=item.val;
    }
    onChange(rebuilt);
   }
   function updateCount(){
    if(summaryText)summaryText.textContent=`${labelWithMark||"映射表"}（${entries.length} 项）`;
   }
   function drawEntries(){
    entriesHost.replaceChildren();
    updateCount();
    if(!entries.length){
     entriesHost.append(el("p","暂无映射项。","tournament-meta"));
     return;
    }
    entries.forEach((entry,index)=>{
     const keyCtrl=input("text",entry.key);
     keyCtrl.placeholder="键名";
     keyCtrl.className="tournament-schema-key";
     const remove=button("删除",event=>{
      event.preventDefault();event.stopPropagation();
      entries.splice(index,1);openIndex=-1;commitMap();drawEntries();
     });
     if(primitiveVal){
      const rowBox=el("div","","tournament-schema-row");
      keyCtrl.oninput=()=>{entry.key=keyCtrl.value;commitMap();};
      const valWrap=el("div","","tournament-schema-row-control");
      valWrap.append(renderSchemaNode(rootSchema,valueSchema,entry.val,next=>{entry.val=next;commitMap();},{depth:depth+1,labelText:""}));
      rowBox.append(keyCtrl,valWrap,remove);
      entriesHost.append(rowBox);
      return;
     }
     const itemDetails=el("details","","tournament-schema-item");
     if(index===openIndex||(openIndex===-1&&index===0&&depth<2))itemDetails.open=true;
     const itemSum=el("summary","","tournament-schema-item-summary");
     const sumTitle=el("span",entry.key||`#${index+1}（未命名键）`);
     const actions=el("span","","tournament-schema-row-actions");
     actions.append(remove);
     itemSum.append(sumTitle,actions);
     keyCtrl.oninput=()=>{
      entry.key=keyCtrl.value;
      sumTitle.textContent=entry.key||`#${index+1}（未命名键）`;
      commitMap();
     };
     const itemBody=el("div","","tournament-schema-body");
     itemBody.append(field("映射键名",keyCtrl),
      renderSchemaNode(rootSchema,valueSchema,entry.val,next=>{entry.val=next;commitMap();},{depth:depth+1,labelText:""}));
     itemDetails.append(itemSum,itemBody);
     entriesHost.append(itemDetails);
    });
   }
   const addBtn=button("+ 添加映射项",()=>{
    let seq=entries.length+1;
    let nextKey=`key_${seq}`;
    const used=new Set(entries.map(item=>item.key));
    while(used.has(nextKey)){seq+=1;nextKey=`key_${seq}`;}
    entries.push({key:nextKey,val:defaultForSchema(rootSchema,valueSchema,true)});
    openIndex=entries.length-1;
    commitMap();
    drawEntries();
   });
   const footer=el("div","","tournament-actions");footer.append(addBtn);
   body.append(entriesHost,footer);
   if(!labelWithMark){drawEntries();return body;}
   const section=el("details","","tournament-schema-section");
   if(depth<2)section.open=true;
   const sum=el("summary");summaryText=el("span");sum.append(summaryText);
   section.append(sum,body);
   drawEntries();
   return section;
  }

  const fallback=textarea(JSON.stringify(value??null,null,2));
  fallback.oninput=()=>{try{onChange(JSON.parse(fallback.value));}catch(_error){}};
  return labelWithMark?field(labelWithMark,fallback):fallback;
 }

 function createRuleEditor({initialSpec,allowTemplate=false,onSpecChange=null}){
  let currentSpec=cloneJson(initialSpec||{});
  let mode="form";
  const node=el("div","","tournament-rule-editor");
  const modeBar=el("div","","tournament-actions tournament-schema-toolbar");
  const formBtn=button("可视化表单",()=>switchMode("form"));
  const jsonBtn=button("JSON 源码",()=>switchMode("json"));
  const formatBtn=button("格式化 JSON",()=>{
   try{jsonEditor.value=JSON.stringify(JSON.parse(jsonEditor.value),null,2);}
   catch(_error){message("JSON 格式不正确",true);}
  });
  modeBar.append(formBtn,jsonBtn);
  if(allowTemplate){
   modeBar.append(button("填入 8选3 预选赛模板",()=>{setSpec(template);message("已载入 8选3 预选赛模板。");}));
  }
  modeBar.append(formatBtn);

  const formHost=el("div","","tournament-schema-form");
  const jsonEditor=textarea(JSON.stringify(currentSpec,null,2));
  jsonEditor.oninput=()=>{
   if(!onSpecChange)return;
   try{onSpecChange(JSON.parse(jsonEditor.value));}catch(_error){}
  };
  node.append(modeBar,formHost,jsonEditor);

  function updateToolbar(){
   formBtn.setAttribute("aria-pressed",mode==="form"?"true":"false");
   jsonBtn.setAttribute("aria-pressed",mode==="json"?"true":"false");
   formHost.hidden=mode!=="form";
   jsonEditor.hidden=mode!=="json";
   formatBtn.hidden=mode!=="json";
  }

  function renderForm(){
   if(!rulesSchema){
    formHost.replaceChildren(el("p","正在加载规则 Schema…","tournament-meta"));
    ensureRulesSchema().then(()=>{
     if(!formHost.isConnected||mode!=="form")return;
     renderForm();
    }).catch(error=>{
     if(!formHost.isConnected)return;
     mode="json";
     jsonEditor.value=JSON.stringify(currentSpec,null,2);
     updateToolbar();
     message(`加载规则 Schema 失败，已切换至 JSON 模式：${error.message}`,true);
    });
    return;
   }
   formHost.replaceChildren(renderSchemaNode(rulesSchema,rulesSchema,currentSpec,next=>{
    currentSpec=next;
    if(onSpecChange)onSpecChange(currentSpec);
   },{depth:0}));
  }

  function switchMode(nextMode){
   if(nextMode===mode)return;
   if(nextMode==="json"){
    jsonEditor.value=JSON.stringify(currentSpec,null,2);
    mode="json";
    updateToolbar();
    return;
   }
   try{
    currentSpec=JSON.parse(jsonEditor.value);
   }catch(_error){
    message("JSON 格式不正确，请修正后再切换到可视化表单。",true);
    return;
   }
   mode="form";
   updateToolbar();
   renderForm();
   if(onSpecChange)onSpecChange(currentSpec);
  }

  function getSpec(){
   if(mode==="json"){
    currentSpec=JSON.parse(jsonEditor.value);
    return cloneJson(currentSpec);
   }
   return cloneJson(currentSpec);
  }

  function setSpec(nextSpec){
   currentSpec=cloneJson(nextSpec||{});
   jsonEditor.value=JSON.stringify(currentSpec,null,2);
   if(mode==="form")renderForm();
   if(onSpecChange)onSpecChange(currentSpec);
  }

  updateToolbar();
  renderForm();
  return {node,getSpec,setSpec};
 }

 function renderRules(){
  const spec=detail.rule_spec||{};
  content.append(renderRuleOverview(spec));
  const ruleEditor=createRuleEditor({initialSpec:spec});
  const save=el("button","保存规则");save.type="button";
  save.onclick=async()=>{
   save.disabled=true;
   try{const updated=await call("update-rule",{id:detail.id,expected_version:detail.rule_version,rule_spec:ruleEditor.getSpec()});detail=updated;await loadList(updated.id);message("规则已保存。");}
   catch(error){message(error.message,true);}
   finally{if(save.isConnected)save.disabled=false;}
  };
  const actions=el("div","","tournament-actions");actions.append(save);
  const editorCard=card("规则配置编辑器");editorCard.append(ruleEditor.node,actions);
  content.append(editorCard,renderSandbox(ruleEditor));
 }

 function renderSandbox(ruleEditor){
  const sandbox=card("规则试算沙盒");
  const rule=detail.rule_spec||{};
  const stage=select(stageOptions(),stages()[0]?.stage_id);
  const track=select((rule.tracks||[]).map(item=>[item.track_id,item.name||item.track_id]),rule.tracks?.[0]?.track_id);
  const game=select((rule.games||[]).map(item=>[item.game_id,item.name||item.game_id]),rule.games?.[0]?.game_id);
  const task=select([], "");const payload=textarea("{}");
  function tasksFor(){
   const stageSpec=stageById(rule,stage.value);const items=stageSpec?.track_pools?.[track.value]?.[game.value]||[];
   task.replaceChildren();for(const item of items)task.append(new Option(item.title||item.task_id,item.task_id));
  }
  stage.onchange=track.onchange=game.onchange=tasksFor;tasksFor();
  const result=el("div","","tournament-sandbox-result");
  const run=button("执行试算",async()=>{
   result.replaceChildren(el("p","计算中…","tournament-meta"));
   try{
    const data=await call("test-rule",{id:detail.id,rule_spec:ruleEditor.getSpec(),stage_id:stage.value,track_id:track.value,game_id:game.value,
     task_id:task.value,raw_payload:JSON.parse(payload.value)});
    result.replaceChildren(el("p",`总分 ${data.total_points}`),el("pre",JSON.stringify({components:data.components,tie_metrics:data.tie_metrics},null,2)));
   }catch(error){result.replaceChildren(el("p",error.message,"tournament-error"));}
  });
  const grid=el("div","","tournament-grid");
  grid.append(field("阶段",stage),field("赛道",track),field("游戏",game),field("课题",task));
  sandbox.append(grid,field("原始成绩 JSON",payload),run,result);
  return sandbox;
 }

 async function loadMembers(){
  content.replaceChildren();
  try{memberData=await call("members?"+new URLSearchParams({id:String(detail.id)}));renderMembers();}
  catch(error){message(error.message,true);}
 }
 function renderMembers(){
  const data=memberData;if(!data)return;
  const {wrap,body}=table(["用户","角色","权限","授权人","操作"]);
  for(const member of data.items){
   const remove=button("移除",async()=>{
    if(!window.confirm(`移除成员 ${member.user_id}？`))return;
    try{await call("member-remove",{id:detail.id,user_id:member.user_id});await loadMembers();message("成员已移除。");}catch(error){message(error.message,true);}
   });
   body.append(row([member.user_id,member.role_preset,member.permissions.join(", "),member.granted_by,remove]));
  }
  const form=el("form","","tournament-card");
  const userId=input("text","");const preset=select(Object.keys(data.role_presets).map(name=>[name,name]),"scorer");
  const choices=el("div","","tournament-permissions");
  const boxes={};
  for(const permission of ["manage_event","manage_participants","submit_score","override_score","sync_score"]){
   const label=el("label");const box=input("checkbox");boxes[permission]=box;label.append(box,el("span",permission));choices.append(label);
  }
  function applyPreset(){const values=data.role_presets[preset.value]||[];for(const [permission,box] of Object.entries(boxes))box.checked=values.includes(permission);}
  preset.onchange=applyPreset;applyPreset();
  const save=el("button","新增 / 更新成员");save.type="submit";
  form.append(field("用户 ID",userId),field("角色预设",preset),el("label","权限点","tournament-field"),choices,save);
  form.onsubmit=async event=>{
   event.preventDefault();
   const permissions=Object.entries(boxes).filter(([,box])=>box.checked).map(([permission])=>permission);
   try{await call("member-upsert",{id:detail.id,user_id:userId.value.trim(),role_preset:preset.value,permissions});await loadMembers();message("成员已保存。");}
   catch(error){message(error.message,true);}
  };
  content.append(wrap,form);if(!data.items.length)content.append(el("p","暂无赛事成员。","tournament-empty"));
 }

 async function loadParticipants(){
  content.replaceChildren();
  if(!participantStage)participantStage=stages()[0]?.stage_id||"";
  const stage=select(stageOptions(),participantStage);
  stage.onchange=()=>{participantStage=stage.value;participantPage=0;render();};
  const bar=el("div","","tournament-inline");bar.append(field("阶段",stage));
  try{
   participantData=await call("participants?"+new URLSearchParams({id:String(detail.id),stage:participantStage,offset:String(participantPage),limit:"20"}));
   content.append(bar);renderParticipants();
  }catch(error){content.append(bar);message(error.message,true);}
 }
 function renderParticipants(){
  const data=participantData;if(!data)return;
  const teamCard=card("队伍");const teams=el("div","","tournament-team-list");
  for(const team of data.teams)teams.append(el("span",`${team.name}（${team.code} / #${team.id}）`,"tournament-badge"));
  if(!data.teams.length)teams.append(el("p","暂无队伍。","tournament-meta"));
  teamCard.append(teams);
  const teamForm=el("form","","tournament-card");
  const teamId=input("text","");const code=input("text","");const name=input("text","");const captain=input("text","");
  const teamSave=el("button","保存队伍");teamSave.type="submit";
  teamForm.append(field("队伍 ID（留空新建）",teamId),field("短码",code),field("名称",name),field("队长用户 ID",captain),teamSave);
  teamForm.onsubmit=async event=>{
   event.preventDefault();
   try{
    const body={id:detail.id,code:code.value.trim(),name:name.value.trim()};
    if(teamId.value.trim())body.team_id=Number(teamId.value);
    if(captain.value.trim())body.captain_user_id=captain.value.trim();
    await call("team-upsert",body);await loadParticipants();message("队伍已保存。");
   }catch(error){message(error.message,true);}
  };
  const create=el("form","","tournament-card");
  const display=input("text","");const uid=input("text","");const external=input("text","");const track=input("text","default");const team=input("text","");
  const createButton=el("button","创建选手");createButton.type="submit";
  create.append(field("昵称",display),field("绑定用户 ID（可空）",uid),field("外部编号",external),field("默认赛道",track),field("队伍 ID",team),createButton);
  create.onsubmit=async event=>{
   event.preventDefault();
   try{
    const body={id:detail.id,display_name:display.value.trim(),track_id:track.value.trim()||undefined};
    if(uid.value.trim())body.user_id=uid.value.trim();
    if(external.value.trim())body.external_code=external.value.trim();
    if(team.value.trim())body.team_id=Number(team.value);
    await call("participant-upsert",body);await loadParticipants();message("选手已创建。");
   }catch(error){message(error.message,true);}
  };
  const update=el("form","","tournament-card");
  const updateId=input("text","");const updateName=input("text","");const updateTrack=input("text","");const updateTeam=input("text","");const updateStatus=input("text","");const updateExternal=input("text","");
  const updateButton=el("button","更新选手");updateButton.type="submit";
  update.append(field("选手 ID",updateId),field("昵称",updateName),field("默认赛道",updateTrack),field("队伍 ID",updateTeam),field("状态",updateStatus),field("外部编号",updateExternal),updateButton);
  update.onsubmit=async event=>{
   event.preventDefault();
   try{
    const body={id:detail.id,participant_id:Number(updateId.value)};
    if(updateName.value.trim())body.display_name=updateName.value.trim();
    if(updateTrack.value.trim())body.track_id=updateTrack.value.trim();
    if(updateTeam.value.trim())body.team_id=Number(updateTeam.value);
    if(updateStatus.value.trim())body.status=updateStatus.value.trim();
    if(updateExternal.value.trim())body.external_code=updateExternal.value.trim();
    await call("participant-upsert",body);await loadParticipants();message("选手已更新。");
   }catch(error){message(error.message,true);}
  };
  const bind=el("form","","tournament-card");
  const bindId=input("text","");const bindUser=input("text","");const bindButton=el("button","绑定 / 解绑身份");bindButton.type="submit";
  bind.append(field("选手 ID",bindId),field("用户 ID（留空解绑）",bindUser),bindButton);
  bind.onsubmit=async event=>{
   event.preventDefault();
   try{await call("participant-bind",{id:detail.id,participant_id:Number(bindId.value),user_id:bindUser.value.trim()||null});await loadParticipants();message("身份绑定已更新。");}
   catch(error){message(error.message,true);}
  };
  const entry=el("form","","tournament-card");
  const entryId=input("text","");const entryStage=select(stageOptions(),participantStage);const entryTrack=input("text","");const games=input("text","");const lock=input("checkbox");
  const entryButton=el("button","保存选报");entryButton.type="submit";
  entry.append(field("选手 ID",entryId),field("阶段",entryStage),field("赛道",entryTrack),field("所选游戏（逗号分隔）",games),field("锁定选报",lock),entryButton);
  entry.onsubmit=async event=>{
   event.preventDefault();
   try{await call("stage-entry-update",{id:detail.id,stage_id:entryStage.value,participant_id:Number(entryId.value),selected_games:splitList(games.value),track_id:entryTrack.value.trim()||null,lock:lock.checked});
    await loadParticipants();message("阶段选报已保存。");}
   catch(error){message(error.message,true);}
  };
  const {wrap,body}=table(["选手","身份","队伍","状态","阶段选报","更新次数"]);
  for(const item of data.items){
   const stageEntry=item.stage_entry;const selection=stageEntry?`${stageEntry.track_id} · ${stageEntry.selected_games.join(", ")||"未选择"}${stageEntry.selection_locked?" · 已锁定":""}`:"未进入阶段";
   body.append(row([`${item.display_name} #${item.id}`,`${item.platform} ${item.user_id||"未绑定"}`,item.team_id??"—",item.status,selection,
    `${item.used_updates} 已用 / ${item.remaining_updates??"不限"}`]));
  }
  const pager=el("div","","tournament-actions");
  const previous=button("上一页",()=>{participantPage=Math.max(0,participantPage-20);loadParticipants();});
  const next=button("下一页",()=>{participantPage+=20;loadParticipants();});
  previous.disabled=participantPage===0;next.disabled=!data.has_more;
  pager.append(previous,el("span",`共 ${data.total} 人`,"tournament-meta"),next);
  content.append(teamCard,teamForm,create,update,bind,entry,wrap,pager);
  if(!data.items.length)content.append(el("p","暂无选手。","tournament-empty"));
 }

 async function loadScoring(){
  content.replaceChildren();
  if(!scoringStage)scoringStage=stages()[0]?.stage_id||"";
  try{
   const participants=await call("participants?"+new URLSearchParams({id:String(detail.id),stage:scoringStage,offset:"0",limit:"50"}));
   renderScoring(participants);
   await loadScores();await loadLogs();
  }catch(error){message(error.message,true);}
 }
 function renderScoring(participants){
  const rule=detail.rule_spec||{};const stageSpec=stageById(rule,scoringStage);if(!stageSpec)return;
  const stageControl=select(stageOptions(),scoringStage);
  stageControl.onchange=()=>{scoringStage=stageControl.value;scoringGame="";scoringTask="";scorePage=0;logPage=0;render();};
  const participant=select((participants.items||[]).map(item=>[item.id,`${item.display_name} #${item.id}`]),scoringParticipant);
  if(!participant.value&&participant.options.length)participant.selectedIndex=0;
  const track=select((rule.tracks||[]).map(item=>[item.track_id,item.name||item.track_id]),tracks()[0]?.track_id);
  const game=select([],"");
  const task=select([],"");
  const fields=el("div","","tournament-grid");const reason=input("text","");const lock=input("checkbox");lock.checked=true;
  const output=el("div","","tournament-preview");
  const values={};
  function refreshGames(){
   const gameIds=Object.keys(stageSpec.track_pools?.[track.value]||{});
   game.replaceChildren();for(const id of gameIds)game.append(new Option(gameById(rule,id)?.name||id,id));
   if(scoringGame&&gameIds.includes(scoringGame))game.value=scoringGame;
   else if(game.options.length)game.selectedIndex=0;
   scoringGame=game.value;
   refreshTasks();
  }
  function refreshTasks(){
   const items=stageSpec.track_pools?.[track.value]?.[game.value]||[];
   task.replaceChildren();for(const item of items)task.append(new Option(item.title||item.task_id,item.task_id));
   const selected=taskById(rule,scoringStage,track.value,game.value,task.value);
   const gameSpec=gameById(rule,game.value);const specs=selected?.input_fields_override||gameSpec?.input_fields||[];
   fields.replaceChildren();
   for(const spec of specs){
    let control;
    if(spec.field_type==="enum")control=select((spec.options||[]).map(option=>[option,option]));
    else if(spec.field_type==="boolean")control=input("checkbox");
    else control=input("number","0");
    values[spec.key]=control;control.dataset.key=spec.key;fields.append(field(`${spec.label||spec.key}（${spec.key}）`,control));
   }
  }
  game.onchange=()=>{scoringGame=game.value;refreshTasks();};track.onchange=refreshGames;task.onchange=refreshTasks;
  refreshGames();
  function payload(){
   const result={};
   for(const [key,control] of Object.entries(values)){
    if(control.type==="checkbox")result[key]=control.checked;
    else if(control.type==="number")result[key]=control.value===""?0:Number(control.value);
    else result[key]=control.value;
   }
   return result;
  }
  function baseBody(){return {id:detail.id,stage_id:scoringStage,participant_id:Number(participant.value),game_id:game.value,task_id:task.value,raw_payload:payload()};}
  const preview=button("预览换算",async()=>{
   output.replaceChildren(el("p","计算中…","tournament-meta"));
   try{
    previewResult=await call("score-preview",baseBody());
    if(!previewResult.allowed){output.replaceChildren(el("p",`不可提交：${previewResult.blocked_reason||previewResult.rejection_code}`,"tournament-error"));return;}
    output.replaceChildren(el("p",`总分 ${previewResult.total_points} · 动作 ${previewResult.action} · ${previewResult.would_consume_quota?"消耗更新次数":"不消耗更新次数"} · 剩余 ${previewResult.remaining_quota_after??"不限"}`),
     el("pre",JSON.stringify({components:previewResult.components,tie_metrics:previewResult.tie_metrics},null,2)));
   }catch(error){output.replaceChildren(el("p",error.message,"tournament-error"));}
  });
  const submit=button("提交成绩",async()=>{
   try{const result=await call("score-submit",baseBody());output.replaceChildren(el("p",`已提交：总分 ${result.total_points}，动作 ${result.action}，剩余更新 ${result.remaining_quota_after??"不限"}`));await loadScores();await loadLogs();}
   catch(error){output.replaceChildren(el("p",error.message,"tournament-error"));}
  });
  const override=button("强制修改",async()=>{
   if(!reason.value.trim()){message("强改必须填写原因。",true);return;}
   try{const body={...baseBody(),reason:reason.value.trim(),lock_record:lock.checked};const result=await call("score-override",body);
    output.replaceChildren(el("p",`已强改：总分 ${result.total_points}，记录 #${result.record_id}${lock.checked?"（已锁定）":""}`));await loadScores();await loadLogs();}
   catch(error){output.replaceChildren(el("p",error.message,"tournament-error"));}
  });
  const panel=card("录分");panel.append(field("阶段",stageControl),field("选手",participant),field("赛道",track),field("游戏",game),field("课题",task),fields,
   field("强改原因 / 作废原因",reason),field("强改后锁定记录",lock),el("div","","tournament-actions"));
  panel.lastChild.append(preview,submit,override);
  panel.append(output);
  content.append(panel);
  scoringParticipant=participant.value;
 }
 async function loadScores(){
  if(!scoringStage)return;
  try{
   scoreData=await call("scores?"+new URLSearchParams({id:String(detail.id),stage:scoringStage,offset:String(scorePage),limit:"20"}));
   renderScores();
  }catch(error){message(error.message,true);}
 }
 function renderScores(){
  const data=scoreData;if(!data)return;
  const panel=card("成绩记录");const {wrap,body}=table(["记录","选手","游戏 / 课题","状态","总分","来源","操作"]);
  for(const item of data.items){
   const voidButton=button("作废",async()=>{
    const reason=window.prompt("请输入作废原因");if(!reason||!reason.trim())return;
    try{await call("score-void",{id:detail.id,score_record_id:item.id,reason:reason.trim()});await loadScores();await loadLogs();message("成绩已作废。");}
    catch(error){message(error.message,true);}
   });
   body.append(row([`#${item.id}`,String(item.participant_id),`${item.game_id} / ${item.task_id}`,item.status,item.total_points,item.locked_by_override?"强改锁定":item.source,voidButton]));
  }
  const pager=el("div","","tournament-actions");
  const previous=button("上一页",()=>{scorePage=Math.max(0,scorePage-20);loadScores();});
  const next=button("下一页",()=>{scorePage+=20;loadScores();});
  previous.disabled=scorePage===0;next.disabled=!data.has_more;
  pager.append(previous,el("span",`共 ${data.total} 条`,"tournament-meta"),next);
  panel.append(wrap,pager);
  if(scorePanel)scorePanel.remove();
  scorePanel=panel;content.append(panel);
  if(!data.items.length)panel.append(el("p","暂无成绩记录。","tournament-meta"));
 }
 async function loadLogs(){
  if(!scoringStage)return;
  try{
   logData=await call("score-logs?"+new URLSearchParams({id:String(detail.id),stage:scoringStage,offset:String(logPage),limit:"20"}));
   renderLogs();
  }catch(error){message(error.message,true);}
 }
 function renderLogs(){
  const data=logData;if(!data)return;
  const panel=card("审计流水");const {wrap,body}=table(["时间","动作","操作者","选手","游戏 / 课题","原因"]);
  for(const item of data.items)body.append(row([item.created_at,String(item.action),item.operator_id,String(item.participant_id),`${item.game_id} / ${item.task_id}`,item.reason||"—"]));
  const pager=el("div","","tournament-actions");
  const previous=button("上一页",()=>{logPage=Math.max(0,logPage-20);loadLogs();});
  const next=button("下一页",()=>{logPage+=20;loadLogs();});
  previous.disabled=logPage===0;next.disabled=!data.has_more;
  pager.append(previous,el("span","按时间倒序","tournament-meta"),next);
  panel.append(wrap,pager);
  if(logPanel)logPanel.remove();
  logPanel=panel;content.append(panel);
  if(!data.items.length)panel.append(el("p","暂无审计记录。","tournament-meta"));
 }

 async function loadRankings(){
  content.replaceChildren();
  const panel=card("榜单");
  if(!boards().length){panel.append(el("p","该赛事未配置榜单。","tournament-meta"));content.append(panel);return;}
  if(!rankingId)rankingId=boards()[0].leaderboard_id;
  const board=select(boards().map(item=>[item.leaderboard_id,item.title||item.leaderboard_id]),rankingId);
  board.onchange=()=>{rankingId=board.value;loadRankings();};
  panel.append(field("榜单",board));
  try{
   rankingData=await call("leaderboard?"+new URLSearchParams({id:String(detail.id),leaderboard:rankingId}));
   const {wrap,body}=table(["排名","名称","总分","破平指标","任务数"]);
   let previousAbove=null;
   for(const item of rankingData.rows){
    if(previousAbove===true&&item.above_cutoff===false){const separator=el("td","晋级线","tournament-cutoff");separator.colSpan=5;body.append(row([separator]));}
    previousAbove=item.above_cutoff;
    body.append(row([String(item.rank),item.display_name,String(item.total_points),JSON.stringify(item.tie_sum||{}),String(item.task_count)]));
   }
   panel.append(wrap);
   if(!rankingData.rows.length)panel.append(el("p","暂无排名数据。","tournament-meta"));
  }catch(error){message(error.message,true);}
  content.append(panel,renderSync());
 }
 function renderSync(){
  const panel=card("外置同步");
  const providers=detail.providers||list?.providers||[];
  if(providers.length){
   const listNode=el("div","","tournament-team-list");
   for(const provider of providers)listNode.append(el("span",`${provider.display_name}（${provider.provider_id}）`,"tournament-badge"));
   panel.append(listNode);
  }else panel.append(el("p","尚未注册外置同步 Provider。","tournament-meta"));
  const stage=select(stageOptions(),scoringStage||stages()[0]?.stage_id);
  const games=input("text","");
  const output=el("div","","tournament-preview");
  function body(){const value={id:detail.id,stage_id:stage.value};const ids=splitList(games.value);if(ids.length)value.game_ids=ids;return value;}
  function show(summary){
   syncSummary=summary;output.replaceChildren(el("p",`${summary.dry_run?"Dry-run":"已执行"} · 应用 ${summary.total_applied} · 跳过 ${summary.total_skipped}`));
   for(const game of summary.games||[]){
    const block=el("div","","tournament-game");block.append(el("strong",`${game.game_id} · ${game.status}${game.error?" · "+game.error:""}`));
    for(const decision of game.decisions||[])block.append(el("p",`#${decision.participant_id} ${decision.game_id}/${decision.task_id} · ${decision.outcome}${decision.reason?" · "+decision.reason:""}`,"tournament-meta"));
    output.append(block);
   }
  }
  const preview=button("Dry-run 预览",async()=>{try{show(await call("sync-preview",body()));}catch(error){message(error.message,true);}});
  const apply=button("执行同步",async()=>{if(!window.confirm("确认执行外置同步？"))return;try{show(await call("sync-apply",body()));await loadScores();await loadLogs();}catch(error){message(error.message,true);}});
  panel.append(field("阶段",stage),field("限定游戏（逗号分隔，可空）",games),el("div","","tournament-actions"));
  panel.lastChild.append(preview,apply);panel.append(output);
  return panel;
 }

 selector.onchange=()=>{currentId=Number(selector.value)||null;creating=false;view="overview";loadDetail();};
 refresh.onclick=()=>loadList();
 loadList();
 return {close(){dead=true;generation++;root.replaceChildren();}};
};
