import {useCallback, useEffect, useRef, useState} from 'react';
import {AppState} from 'react-native';
import {invoke} from '../runtime';

const PAGE = 24;
const cursor = post => [post.created_at,post.id];

// 切换档案或先后两次刷新时，只接受当前页面最新一次读取的结果。
export default function useMoments({snapshot, notify, covered}) {
  const [page,setPage] = useState({posts:[],inbox:[],has_more:false,unread:0});
  const [loading,setLoading] = useState('first');
  const [loadError,setLoadError] = useState('');
  const [active,setActive] = useState(AppState.currentState === 'active');
  const [visible,setVisible] = useState([]);
  const seen = useRef(new Set());
  const sending = useRef(false);
  const [revision,setRevision] = useState(0);
  const model = useRef(page);
  const callbacks = useRef({notify});
  callbacks.current = {notify};
  const inflight = useRef(0);
  const generation = useRef(0);
  const viewable = useRef(({viewableItems})=>{
    setVisible(viewableItems.filter(entry=>entry.isViewable && entry.item.key).map(entry=>entry.item.key));
  });

  const load = useCallback(async(kind='reload')=>{
    const current = model.current;
    const append = kind === 'more';
    if (append && (inflight.current || !current.has_more)) return;
    const job = ++generation.current;
    inflight.current = job;
    setLoading(kind);
    setLoadError('');
    try {
      // 已展开的旧页仍保留在列表中。翻页游标必须同时包含时间与编号。
      const posts = append ? [...current.posts] : [];
      const required = append ? posts.length + PAGE : Math.max(PAGE,current.posts.length);
      let first, result;
      do {
        const before = posts.length ? cursor(posts[posts.length-1]) : null;
        result = await invoke('moments_list',{limit:Math.min(200, required-posts.length),before,include_inbox:!before});
        if (job !== generation.current) return;
        if (!first) first = result;
        posts.push(...result.posts);
      } while (result.has_more && result.posts.length && posts.length < required);
      const next = {...(append ? current : first),posts,has_more:result.has_more};
      model.current = next;
      setPage(next);
      if (!append) setRevision(n=>n+1);
    } catch (error) {
      if (job === generation.current) setLoadError(error.message);
    } finally {
      if (job === generation.current) {
        inflight.current = 0;
        setLoading('');
      }
    }
  },[]);

  useEffect(()=>{
    const sub = AppState.addEventListener('change',next=>setActive(next==='active'));
    return ()=>{generation.current++; sub.remove();};
  },[]);

  useEffect(()=>{
    if (active) load(model.current.posts.length ? 'sync' : 'first');
  },[active,load,snapshot.moments_revision,snapshot.profile.version]);

  useEffect(()=>{
    if (!active || covered || loading || loadError || !page.unread || !visible.length) return;
    // 仅累计前台且无遮挡时持续可见的收件条目。普通动态、折叠的评论不算已读。
    const timer = setTimeout(async()=>{
      if (AppState.currentState!=='active' || page!==model.current || inflight.current) return;
      const ids = page.inbox.map(item=>item.key);
      for (const key of visible) seen.current.add(key);
      if (sending.current || ids.length!==page.unread || !ids.every(key=>seen.current.has(key))) return;
      sending.current = true;
      try {
        const receipt = await invoke('mark_read',{seen_ids:ids});
        if (receipt.unread) {
          await load('sync');
        } else {
          seen.current.clear();
          if (page===model.current) {
            // 已读通知负责刷新主页角标。保留已展示正文，避免阅读中途列表突然跳动。
            model.current = {...page,unread:0};
            setPage(model.current);
          }
        }
      } catch(e) { callbacks.current.notify(e.message); }
      finally { sending.current=false; }
    },240);
    return ()=>clearTimeout(timer);
  },[active,covered,visible,page,loading,loadError,load]);

  return {page,load,loading,loadError,revision,viewable:viewable.current};
}
