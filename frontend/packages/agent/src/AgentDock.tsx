import {FormEvent, MutableRefObject, useEffect, useRef, useState} from 'react';
import {AgentStatus, ChatMessage, loadServices, Project, Service, startAgent, stopAgent, resumeAgent, streamChat} from '@tracefix/api-client';
import {statusLabel} from '@tracefix/runs-ui';
import {phaseLabel, serviceLabel, statusTone} from '@tracefix/presentation';
import {Icon, IconName} from '@tracefix/presentation/icons';

interface Props {project?: Project; agent: AgentStatus; onStarted: (agent: AgentStatus) => void; onRun: () => void; report: (error: unknown) => void}
interface ServiceOption {id: Service; label: string}
type SetBusy = (busy: boolean) => void;

const RUN_GOAL_MAX = 4000;
const CHAT_MESSAGE_MAX = 8000;
const RUN_GOAL_MIN = 5;
// 模式说明与示例目标按 service id 映射；未知模式只显示服务端返回的 label。
const modeDescriptions: Record<string, string> = {
  test: '只探索并报告问题，不修改代码。',
  repair: '发现问题后在隔离工作区修改代码，并以验证结果决定结论。',
  chat: '只读咨询，不启动运行；选中项目时可只读查看项目文件。',
};
const modeIcons: Record<string, IconName> = {test: 'flask', repair: 'wrench', chat: 'chat'};
const exampleGoals: Record<string, string[]> = {
  test: ['检查登录页输入错误密码后是否给出明确提示', '回归检查列表页的分页、搜索与排序是否正确'],
  repair: ['修复刷新页面后筛选条件丢失的问题', '修复提交表单后没有成功反馈的问题'],
  chat: ['这个项目的前端入口文件在哪里？', '怎样为表单校验补充回归测试？'],
};

const isRunMode = (service: Service) => service !== 'chat';
const modeName = (option: ServiceOption) => serviceLabel(option.id) !== option.id ? serviceLabel(option.id) : option.label;

// 停止 / 继续只作用于 Task；继续与提交共用 submitPending，防止并发请求。
function useRunControls(agent: AgentStatus, onStarted: Props['onStarted'], report: Props['report'], submitPending: MutableRefObject<boolean>, setBusy: SetBusy) {
  const [stopping, setStopping] = useState(false);
  const stopPending = useRef(false);
  async function stop() {
    // 没有 taskId 时无从停止。
    const taskId = agent.taskId;
    if (stopPending.current || !agent.canStop || !taskId) return;
    stopPending.current = true; setStopping(true);
    try {onStarted(await stopAgent(taskId));}
    catch (error) {report(error);}
    finally {stopPending.current = false; setStopping(false);}
  }
  async function resume() {
    if (submitPending.current || !agent.taskId || !agent.canResume) return;
    submitPending.current = true; setBusy(true);
    try {onStarted(await resumeAgent(agent.taskId));}
    catch (error) {report(error);}
    finally {submitPending.current = false; setBusy(false);}
  }
  return {stopping, stop, resume};
}

interface ConversationInput {project?: Project; agent: AgentStatus; services: ServiceOption[]; service: Service; goal: string; setGoal: (update: string | ((current: string) => string)) => void; onStarted: Props['onStarted']; report: Props['report']; submitPending: MutableRefObject<boolean>; setBusy: SetBusy}

// 对话按项目分组保存；chat 走流式接口，运行模式调用 startAgent。
function useConversation({project, agent, services, service, goal, setGoal, onStarted, report, submitPending, setBusy}: ConversationInput) {
  const [messages, setMessages] = useState<Record<string, ChatMessage[]>>({}), [streamingProject, setStreamingProject] = useState('');
  const projectKey = project?.id || 'workspace';
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (submitPending.current || !services.length || !goal.trim() || (service !== 'chat' && (agent.running || !project?.ready))) return;
    if (service !== 'chat' && goal.trim().length < RUN_GOAL_MIN) {report(new Error('运行目标至少需要 5 个字符')); return;}
    submitPending.current = true;
    const text = goal.trim(), key = projectKey, history = messages[key] || [], selectedService = service;
    const assistantIndex = history.length + 1;
    setBusy(true); setStreamingProject(key);
    const update = (work: (items: ChatMessage[]) => ChatMessage[]) => setMessages(previous => ({...previous, [key]: work(previous[key] || [])}));
    update(items => [...items, {role: 'user', content: text}, {role: 'assistant', content: ''}]);
    setGoal('');
    try {
      if (selectedService === 'chat') await streamChat(text, history, project?.id || '',
        delta => update(items => items.map((item, index) => index === assistantIndex ? {...item, content: item.content + delta} : item)),
        delta => update(items => items.map((item, index) => index === assistantIndex ? {...item, reasoning: (item.reasoning || '') + delta} : item)));
      else {
        if (!project) throw new Error('请先选择目标项目');
        const status = await startAgent(text, selectedService, project.id); onStarted(status);
        update(items => items.map((item, index) => index === assistantIndex ? {...item, content: `${project.id} 的${serviceLabel(selectedService)}已启动。运行记录中可查看阶段和日志。`} : item));
      }
    } catch (error) {
      report(error);
      update(items => items.map((item, index) => index === assistantIndex ? {...item, content: item.content + '\n请求未完成，请查看错误提示后重试。'} : item));
      setGoal(current => current || text);
    } finally {submitPending.current = false; setBusy(false); setStreamingProject('');}
  }
  return {conversation: messages[projectKey] || [], streaming: streamingProject === projectKey, submit};
}

interface ReadinessInput {project?: Project; agent: AgentStatus; services: ServiceOption[]; service: Service; goal: string}

// 按钮禁用条件不变；这里只给出第一条未满足的原因，空目标不算阻塞。
function blockReason({project, agent, services, service, goal}: ReadinessInput) {
  if (!services.length) return '正在读取服务模式…';
  if (isRunMode(service) && !project) return '请先在顶栏选择目标项目';
  if (isRunMode(service) && !project?.ready) return '当前项目尚未配置完成';
  if (isRunMode(service) && agent.running) return '已有运行在进行，请等待结束或停止';
  if (isRunMode(service) && goal.trim() && goal.trim().length < RUN_GOAL_MIN) return `目标至少 ${RUN_GOAL_MIN} 个字符`;
  return '';
}

function ModePicker({services, service, disabled, onChange}: {services: ServiceOption[]; service: Service; disabled: boolean; onChange: (id: Service) => void}) {
  const current = services.find(item => item.id === service);
  return <div className="dock-section">
    <div className="segmented" role="group" aria-label="服务模式">
      {services.map(item => <button key={item.id} type="button" title={item.label} onClick={() => onChange(item.id)} disabled={disabled} aria-pressed={service === item.id}>
        {modeIcons[item.id] && <Icon name={modeIcons[item.id]} size={14}/>}{modeName(item)}
      </button>)}
    </div>
    <p className="mode-desc">{modeDescriptions[service] || current?.label || '正在读取服务模式…'}</p>
  </div>;
}

function ReadinessChecklist({project, agent}: {project?: Project; agent: AgentStatus}) {
  const checks = [
    {label: '已选择项目', ok: Boolean(project), detail: undefined},
    {label: '项目配置就绪', ok: Boolean(project?.ready), detail: project && !project.ready ? project.issue || undefined : undefined},
    {label: '没有正在进行的运行', ok: !agent.running, detail: undefined},
  ];
  return <ul className="readiness" aria-label="就绪检查">
    {checks.map(check => <li key={check.label} className={check.ok ? 'ok' : 'pending'}>
      <Icon name={check.ok ? 'check-circle' : 'x-circle'} size={14}/>
      <span>{check.label}<span className="sr-only">{check.ok ? '：已满足' : '：未满足'}</span>{check.detail && <small>{check.detail}</small>}</span>
    </li>)}
  </ul>;
}

interface ActiveRunProps {agent: AgentStatus; busy: boolean; stopping: boolean; onRun: () => void; onStop: () => void; onResume: () => void}

function ActiveRunCard({agent, busy, stopping, onRun, onStop, onResume}: ActiveRunProps) {
  const status = agent.status || '';
  return <div className="active-run">
    <div className="active-run-main">
      <span className={'badge dot ' + statusTone(status || 'idle')}>{statusLabel(status)}</span>
      <span className="active-run-copy"><strong className="truncate">{agent.projectId}</strong><small>{agent.phase ? phaseLabel(agent.phase) : '等待进程反馈'}</small></span>
      <button type="button" className="icon-button" onClick={onRun} aria-label="打开运行详情" title="打开运行详情"><Icon name="external"/></button>
    </div>
    {agent.running && <button type="button" className="secondary sm danger" disabled={busy || stopping || !agent.canStop || !agent.taskId} title={agent.stopUnavailableReason} onClick={onStop}>
      <Icon name="stop" size={14}/>{stopping || agent.status === 'stopping' ? '停止中…' : '停止'}</button>}
    {!agent.running && agent.canResume && <button type="button" className="secondary sm" disabled={busy} onClick={onResume}><Icon name="play" size={14}/>继续</button>}
    {agent.running && agent.stopUnavailableReason && agent.status !== 'stopping' && <small className="dock-footnote">{agent.stopUnavailableReason}</small>}
    {agent.stopError && <small className="dock-footnote danger-text" role="alert">{agent.stopError}</small>}
  </div>;
}

function ChatIntro({service, onExample}: {service: Service; onExample: (text: string) => void}) {
  const intro = isRunMode(service) ? '写下要验证或修复的目标：操作步骤、预期表现与实际结果越具体越好。' : '向 TraceFix 提问，切换页面时对话会保留。';
  return <div className="chat-intro">
    <p>{intro}</p>
    <div className="example-goals" aria-label="示例目标">
      {(exampleGoals[service] || []).map(example => <button type="button" key={example} className="example-goal" onClick={() => onExample(example)}>
        <Icon name="spark" size={14}/><span>{example}</span>
      </button>)}
    </div>
  </div>;
}

function MessageItem({message, streaming}: {message: ChatMessage; streaming: boolean}) {
  return <div className={'chat-message ' + message.role}>
    <small>{message.role === 'user' ? '你' : 'TraceFix'}</small>
    {message.role === 'assistant' && !!message.reasoning && <details className="thinking-block" open={streaming}><summary>思考过程</summary><pre>{message.reasoning}</pre></details>}
    <p>{message.content || (streaming ? '正在处理…' : '未返回内容')}</p>
  </div>;
}

function ChatWindow({conversation, service, busy, streaming, onExample}: {conversation: ChatMessage[]; service: Service; busy: boolean; streaming: boolean; onExample: (text: string) => void}) {
  const viewport = useRef<HTMLDivElement>(null);
  useEffect(() => {viewport.current?.scrollTo({top: viewport.current.scrollHeight});}, [conversation.length, conversation.at(-1)?.content, conversation.at(-1)?.reasoning]);
  return <div className="chat-window" ref={viewport} aria-live="polite">
    {!conversation.length && <ChatIntro service={service} onExample={onExample}/>}
    {conversation.map((message, index) => <MessageItem key={index} message={message} streaming={busy && streaming}/>)}
  </div>;
}

interface ComposerProps {service: Service; goal: string; busy: boolean; disabled: boolean; reason: string; onGoal: (goal: string) => void; onSubmit: (event: FormEvent) => void}
// 提交按钮按模式写明动作，避免用户不清楚点下去是测试还是修复。
const submitLabels: Record<Service, string> = {repair: '启动修复', test: '启动测试', chat: '发送 ↑'};

function Composer({service, goal, busy, disabled, reason, onGoal, onSubmit}: ComposerProps) {
  const chat = !isRunMode(service), limit = chat ? CHAT_MESSAGE_MAX : RUN_GOAL_MAX;
  return <form className="run-composer" onSubmit={onSubmit}>
    <label htmlFor="run-goal">{chat ? '发送消息' : '新的运行目标'}</label>
    <textarea id="run-goal" value={goal} onChange={event => onGoal(event.target.value)} maxLength={limit} aria-describedby="run-goal-hint"
      onKeyDown={event => {if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {event.preventDefault(); event.currentTarget.form?.requestSubmit();}}}
      placeholder={chat ? '向 TraceFix 提问…' : '例如：修复刷新页面后筛选条件丢失的问题'}/>
    {reason && <p className="composer-reason"><Icon name="info" size={14}/>{reason}</p>}
    <div className="composer-footer">
      <span id="run-goal-hint" className="composer-hint"><span className="composer-count">{goal.length} / {limit}</span><span className="composer-keys"><kbd>Enter</kbd> 发送 · <kbd>Shift</kbd>+<kbd>Enter</kbd> 换行</span></span>
      <button className="primary" disabled={disabled}>{busy ? '处理中…' : submitLabels[service]}</button>
    </div>
  </form>;
}

function DockHeader({project, service}: {project?: Project; service: Service}) {
  return <div className="dock-heading">
    <span className="dock-mark" aria-hidden="true"><Icon name={isRunMode(service) ? 'play' : 'assistant'} size={16}/></span>
    <div><h2>{isRunMode(service) ? '启动运行' : '对话咨询'}</h2><span className="truncate">{project?.id || '未选择项目'}</span></div>
  </div>;
}

export function AgentDock({project, agent, onStarted, onRun, report}: Props) {
  const [services, setServices] = useState<ServiceOption[]>([]), [service, setService] = useState<Service>('repair');
  const [goal, setGoal] = useState(''), [busy, setBusy] = useState(false);
  const submitPending = useRef(false);
  const controls = useRunControls(agent, onStarted, report, submitPending, setBusy);
  const chat = useConversation({project, agent, services, service, goal, setGoal, onStarted, report, submitPending, setBusy});
  useEffect(() => {loadServices().then(setServices).catch(report);}, [report]);
  const disabled = busy || !services.length || !goal.trim() || (isRunMode(service) && (agent.running || !project?.ready));
  const fillExample = (text: string) => {setGoal(text); document.getElementById('run-goal')?.focus();};
  return <aside className="assistant-dock" id="assistant-panel" aria-label="Agent 对话面板">
    <DockHeader project={project} service={service}/>
    <ModePicker services={services} service={service} disabled={busy} onChange={setService}/>
    {isRunMode(service) && <ReadinessChecklist project={project} agent={agent}/>}
    {!!agent.id && <ActiveRunCard agent={agent} busy={busy} stopping={controls.stopping} onRun={onRun} onStop={controls.stop} onResume={controls.resume}/>}
    <ChatWindow conversation={chat.conversation} service={service} busy={busy} streaming={chat.streaming} onExample={fillExample}/>
    <Composer service={service} goal={goal} busy={busy} disabled={disabled} reason={busy ? '' : blockReason({project, agent, services, service, goal})} onGoal={setGoal} onSubmit={chat.submit}/>
  </aside>;
}
