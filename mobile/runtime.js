import {requireNativeModule} from 'expo';
export const native = requireNativeModule('LiteHost');
let counter = 0;
let version;
let last = 0;
let refreshing;
let queued = [];
let receive;

export async function attach() {
  if (refreshing) return refreshing;
  refreshing = native.attach().then(json => {
    const state = JSON.parse(json);
    const {v,runtime_id,profile_version,seq} = state;
    version = {v,runtime_id,profile_version};
    last = seq;
    receive?.({type:'snapshot',payload:state});
    return state;
  }).finally(() => {
    refreshing = null;
    const pending = queued;
    queued = [];
    pending.forEach(route);
  });
  return refreshing;
}
function route(event) {
  if (refreshing || !version) { queued.push(event); return; }
  if (version.runtime_id !== event.runtime_id || version.profile_version !== event.profile_version ||
      event.seq > last + 1) { attach().catch(failure); return; }
  if (event.seq <= last) return;
  last = event.seq;
  receive?.(event);
}
function failure(error) { receive?.({type:'failure',payload:{error:error.message}}); }
export function subscribe(listener) {
  receive = listener;
  const sub = native.addListener('onEvent', ({json})=>route(JSON.parse(json)));
  attach().catch(failure);
  return () => { sub.remove(); receive = undefined; };
}
export async function invoke(command,args={}) {
  if (!version) throw Error('本机档案正在加载');
  const id = Date.now() + '-' + (++counter);
  const method = ['save_one_key','save_manual_model'].includes(command) ? 'configure':'invoke';
  const req = {...version,op_id:id,command,args};
  const reply = JSON.parse(await native[method](JSON.stringify(req)));
  if (reply.op_id !== id || reply.runtime_id !== version.runtime_id) throw Error('操作已过期');
  if (reply.profile_version !== version.profile_version || reply.error?.code === 'STALE_PROFILE') {
    await attach();
    if (command !== 'commit_archive') throw Error('档案已更新');
  }
  if (!reply.ok) throw Error(reply.error.message);
  return reply.result;
}
