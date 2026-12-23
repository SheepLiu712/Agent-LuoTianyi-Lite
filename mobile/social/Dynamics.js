import React, {useEffect, useRef, useState} from 'react';
import {
  ActivityIndicator, BackHandler, FlatList, Image, Keyboard, Modal, Pressable,
  ScrollView, StyleSheet, Text, TextInput, View,
} from 'react-native';
import {invoke} from '../runtime';
import {light,night} from '../settings/controls';
import Post, {localTime} from './Post';
import useMoments from './useMoments';

const viewability = {viewAreaCoveragePercentThreshold:70};
const emptyDraft = {text:'',parent:null};

function Update({item,theme}) {
  const comment = item.source_type==='comment';
  const label = comment ? '天依的回复' : item.source_type==='diary' ? '天依日记' : '天依的动态';
  return <View style={[s.update,{backgroundColor:theme.card,borderColor:theme.accent}]}>
    <Text style={{color:theme.accent,fontSize:15,fontWeight:'600'}}>{label} · {localTime(item.created_at)}</Text>
    {comment && <Text numberOfLines={2} style={{color:theme.soft,fontSize:15}}>
      动态：{item.post_content || '原动态不可用'}
    </Text>}
    {!!item.parent_content && <Text numberOfLines={2} style={{color:theme.soft,fontSize:15}}>
      回复：{item.parent_content}
    </Text>}
    <Text style={{fontSize:17,lineHeight:25,color:theme.text}}>{item.content}</Text>
  </View>;
}

function Header({theme,editor,back,action,disabled,top}) {
  return <View style={[s.header,{backgroundColor:theme.surface,borderColor:theme.border}]}>
    <Pressable style={s.headerButton} accessibilityRole="button" onPress={back}>
      <Text style={[s.action,{color:theme.accent}]}>{editor?'退出编辑':'返回'}</Text>
    </Pressable>
    <Pressable style={{flex:1}} onPress={top} disabled={editor}>
      <Text accessibilityRole="header" style={[s.title,{color:theme.text}]}>{editor?'发一条动态':'动态'}</Text>
    </Pressable>
    <Pressable style={[s.headerButton,{alignItems:'flex-end',opacity:disabled?0.4:1}]}
      accessibilityRole="button" disabled={disabled} onPress={action}>
      <Text style={[s.action,{color:theme.accent}]}>{editor?'发布':'刷新'}</Text>
    </Pressable>
  </View>;
}

function ConfirmExit({theme,editor,dismiss,discard}) {
  return <Modal visible animationType="fade" transparent onRequestClose={dismiss}>
    <View style={s.shade}>
      <View style={[s.confirm,{backgroundColor:theme.surface}]}>
        <Text style={[s.title,{color:theme.text}]}>退出编辑？</Text>
        <Text style={{color:theme.soft,fontSize:16}}>{editor?'尚未发布的动态将丢失。':'未发送的评论将丢失。'}</Text>
        <View style={{flexDirection:'row',justifyContent:'space-between'}}>
          <Pressable style={s.headerButton} onPress={dismiss} accessibilityRole="button">
            <Text style={[s.action,{color:theme.accent}]}>继续编辑</Text>
          </Pressable>
          <Pressable style={s.headerButton} onPress={discard} accessibilityRole="button">
            <Text style={[s.action,{textAlign:'right',color:theme.danger}]}>退出</Text>
          </Pressable>
        </View>
      </View>
    </View>
  </Modal>;
}

export default function Dynamics({dark,close,notify,refresh,snapshot}) {
  const theme = dark ? night : light;
  const list = useRef(null);
  const lock = useRef(false);
  const [editor,setEditor] = useState(false);
  const [confirm,setConfirm] = useState(false);
  const [posting,setPosting] = useState(false);
  const [text,setText] = useState('');
  const [expanded,setExpanded] = useState(null);
  const [drafts,setDrafts] = useState({});
  const [image,setImage] = useState(null);
  const [typing,setTyping] = useState(Keyboard.isVisible());
  const {page,loading,load,loadError,revision,viewable} = useMoments({
    snapshot,notify,covered:!!(editor || image || confirm || typing),
  });
  const top = ()=>list.current?.scrollToOffset({offset:0,animated:true});

  function exit() {
    setConfirm(false);
    if (editor) {
      setText('');
      setEditor(false);
    } else close();
  }
  function back() {
    if (lock.current) return true;
    Keyboard.dismiss();
    if (editor ? text.trim() : Object.values(drafts).some(d=>d.text.trim())) setConfirm(true);
    else exit();
    return true;
  }
  useEffect(()=>{
    const sub = BackHandler.addEventListener('hardwareBackPress',back);
    return ()=>sub.remove();
  },[editor,text,drafts,close]);
  useEffect(()=>{
    const show = Keyboard.addListener('keyboardDidShow',()=>setTyping(true));
    const hide = Keyboard.addListener('keyboardDidHide',()=>setTyping(false));
    return ()=>{show.remove();hide.remove();};
  },[]);

  async function publish(postId) {
    const draft = postId ? drafts[postId] : null;
    const content = (postId ? draft?.text : text)?.trim();
    if (!content || lock.current) return;
    lock.current = true;
    setPosting(true);
    try {
      if (postId) {
        await invoke('comment',{post_id:postId,content,parent_comment_id:draft.parent});
        setDrafts(old=>({...old,[postId]:emptyDraft}));
      } else {
        await invoke('publish_post',{content});
        setText('');
        setEditor(false);
        setExpanded(null);
        top();
      }
      Keyboard.dismiss();
      await load('sync');
    } catch (e) { notify(e.message); }
    finally {lock.current=false;setPosting(false);}
  }

  function renderPost({item}) {
    if (item.key) return <Update item={item} theme={theme}/>;
    return <Post post={item} theme={theme} avatar={snapshot.avatar.uri}
      revision={revision} expanded={expanded===item.id}
      toggle={()=>{Keyboard.dismiss();setExpanded(current=>current===item.id ? null : item.id);}}
      draft={drafts[item.id] || emptyDraft}
      change={draft=>setDrafts(old=>({...old,[item.id]:draft}))}
      send={()=>publish(item.id)} submitting={posting} preview={setImage}/>;
  }
  return <View style={[s.fill,{backgroundColor:theme.root}]}>
    <Header theme={theme} back={back} top={top} action={()=>load()} disabled={!!loading}/>
    {!!loadError && <Text style={[s.notice,{color:theme.danger}]}>{loadError}</Text>}
    <FlatList ref={list} data={[...page.inbox,...page.posts]} renderItem={renderPost} keyExtractor={row=>row.key || 'feed:'+row.id}
      ListHeaderComponent={page.inbox.length ? <Text accessibilityRole="header" style={{fontSize:17,fontWeight:'700',color:theme.text}}>
        {page.unread ? '未读更新 · '+page.unread : '近期更新'}
      </Text> : null}
      style={s.fill} contentContainerStyle={s.content} keyboardShouldPersistTaps="handled"
      onRefresh={()=>load()} refreshing={loading==='reload'}
      viewabilityConfig={viewability} onViewableItemsChanged={viewable}
      onEndReachedThreshold={0.2} onEndReached={()=>{if(!loadError && !editor) load('more');}}
      ListEmptyComponent={loading ? <ActivityIndicator color={theme.accent}/> : !loadError &&
        <Text style={[s.notice,{color:theme.muted}]}>这里还没有动态</Text>}
      ListFooterComponent={loading==='more' ? <ActivityIndicator color={theme.accent}/> :
        page.posts.length>0 && !page.has_more ?
        <Text style={[s.notice,{color:theme.muted}]}>没有更多动态了</Text> : null}/>
    {!typing && <Pressable style={s.fab} onPress={()=>setEditor(true)}
      accessibilityRole="button" accessibilityLabel="发布新动态" disabled={posting}>
      <Image source={require('./add_dynamic.png')} style={{width:58,height:58}}/>
    </Pressable>}

    {editor && <View accessibilityViewIsModal style={[StyleSheet.absoluteFill,{backgroundColor:theme.root}]}>
      <Header theme={theme} editor back={back} action={()=>publish(null)} disabled={!text.trim() || posting}/>
      <ScrollView contentContainerStyle={{padding:18,gap:12}} keyboardShouldPersistTaps="handled">
        <TextInput style={[s.input,{backgroundColor:theme.card,borderColor:theme.border,color:theme.text}]}
          value={text} onChangeText={setText} editable={!posting}
          autoFocus multiline accessibilityLabel="动态内容" textAlignVertical="top"
          placeholder="分享一点最近发生的事…" placeholderTextColor={theme.muted}/>
        <Text style={{color:theme.soft,fontSize:14,lineHeight:20}}>
          私密动态保存在本机。天依处理动态和评论时，会将相关内容发送给你配置的模型服务。
        </Text>
      </ScrollView>
    </View>}
    {image && <Modal visible onRequestClose={()=>setImage(null)}>
      <Pressable style={s.preview} accessibilityRole="button" accessibilityLabel="关闭原图" onPress={()=>setImage(null)}>
        <Image style={s.fill} resizeMode="contain" source={{uri:image}}
          onError={()=>{setImage(null);notify('无法打开图片原件');}}/>
      </Pressable>
    </Modal>}
    {confirm && <ConfirmExit theme={theme} editor={editor} dismiss={()=>setConfirm(false)} discard={exit}/>}
  </View>;
}

const s = StyleSheet.create({
  fill:{flex:1},preview:{flex:1,backgroundColor:'black'},
  header:{flexDirection:'row',alignItems:'center',justifyContent:'space-between',paddingHorizontal:16,paddingVertical:6,borderBottomWidth:1},
  headerButton:{justifyContent:'center',minWidth:72,minHeight:44},
  action:{fontSize:16,fontWeight:'600'},
  title:{textAlign:'center',fontSize:18,fontWeight:'700'},
  update:{gap:8,borderLeftWidth:3,borderRadius:10,padding:14},
  content:{paddingHorizontal:16,paddingTop:14,paddingBottom:108,gap:12},
  notice:{textAlign:'center',padding:20,fontSize:14},
  fab:{position:'absolute',right:20,bottom:32,width:58,height:58},
  shade:{flex:1,justifyContent:'center',alignItems:'center',backgroundColor:'rgba(0,0,0,0.44)',padding:20},
  confirm:{width:'100%',maxWidth:400,padding:20,borderRadius:16,gap:20},
  input:{minHeight:210,borderWidth:1,borderRadius:8,padding:14,fontSize:16,lineHeight:23},
});
