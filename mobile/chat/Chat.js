// 双端版 ChatScreen、ChatBubbles 和 VoiceInputBar 的本机档案适配。
import React, {useMemo, useRef, useState} from 'react';
import {
  ActivityIndicator, FlatList, Image, Keyboard, Modal, Pressable,
  StyleSheet, Text, TouchableOpacity, View,
} from 'react-native';
import InputBar from './InputBar';
import Message from './Message';
import {useMessageScroll} from './useChatScroll';

const lightTheme = {
  chatList:'#E8E8E8', inputBar:'#f0f0f0', inputBackground:'#ffffff', inputText:'#243447',
  placeholder:'#767676', border:'#d9e1e8', accentSoft:'#e8f6ff', accent:'#1674a3',
  userBubble:'#ffffff', botBubble:'#88EDFF', bubbleText:'#000000',
};
const darkTheme = {
  chatList:'#121A22', inputBar:'#151C24', inputBackground:'#202A34', inputText:'#EEF4F8',
  placeholder:'#9BABB6', border:'#2E3946', accentSoft:'#12384B', accent:'#BDEEFF',
  userBubble:'#2B3542', botBubble:'#0D5B73', bubbleText:'#F4FAFC',
};

export default function Chat({
  snapshot, messages, hasMore, loadMore, pickImage, openSettings, replay, stop, playing, dark, notify,
}) {
  const theme = dark ? darkTheme : lightTheme;
  const newestFirst = useMemo(() => messages.slice().reverse(), [messages]);
  const [original, setOriginal] = useState(null);
  const [loading, setLoading] = useState(false);
  const pending = useRef(false);

  async function older() {
    if (!hasMore || pending.current) return;
    pending.current = true;
    setLoading(true);
    try { await loadMore(); }
    catch (error) { notify(error.message); }
    finally { pending.current = false; setLoading(false); }
  }

  async function onPlay(item) {
    try {
      if (playing === item.id) await stop();
      else await replay(item);
    } catch (error) { notify(error.message); }
  }

  const scroll = useMessageScroll(messages, older);
  const closeImage = () => setOriginal(null);
  return (
    <View style={[s.fill,{backgroundColor:theme.chatList}]}>
      <View style={s.fill}>
        <FlatList ref={scroll.flatListRef} style={s.fill} contentContainerStyle={s.content}
          data={newestFirst} inverted keyExtractor={item => item.id}
          keyboardShouldPersistTaps="handled"
          maintainVisibleContentPosition={scroll.maintainVisibleContentPosition}
          ListHeaderComponent={scroll.layoutKey !== null
            ? <View key={scroll.layoutKey} collapsable={false} onLayout={scroll.onBottomLayout}/> : null}
          renderItem={({item}) => <Message item={item} theme={theme} avatar={snapshot.avatar?.uri}
            playing={item.id === playing} onPlay={onPlay} preview={setOriginal}/>}
          onEndReached={scroll.onEndReached} onEndReachedThreshold={0.1}
          onScroll={scroll.onScroll} scrollEventThrottle={16}
          onScrollBeginDrag={() => { Keyboard.dismiss(); scroll.onScrollBeginDrag(); }}
          onScrollEndDrag={scroll.onScrollEndDrag}
          onMomentumScrollBegin={scroll.onMomentumScrollBegin}
          onMomentumScrollEnd={scroll.onMomentumScrollEnd}
          ListFooterComponent={hasMore ? <TouchableOpacity accessibilityRole="button"
            style={s.footer} onPress={older} disabled={loading}>
            {loading ? <ActivityIndicator color={theme.accent}/>
              : <Text style={{color:theme.accent}}>加载更早的消息</Text>}
          </TouchableOpacity> : null}/>
        {scroll.unreadNewCount > 0 && <TouchableOpacity accessibilityRole="button"
          style={[s.unread,{backgroundColor:theme.accentSoft,borderColor:theme.border}]}
          onPress={scroll.returnToBottom}>
          <Text style={{color:theme.accent}}>有 {scroll.unreadNewCount} 条新消息 ↓</Text>
        </TouchableOpacity>}
      </View>
      <InputBar models={snapshot.models} theme={theme} openSettings={openSettings}
        pickImage={pickImage} notify={notify}/>
      {original && <Modal visible onRequestClose={closeImage} animationType="fade">
        <Pressable style={s.preview} accessibilityRole="button" accessibilityLabel="关闭原图" onPress={closeImage}>
          <Image source={{uri:original}} style={s.fill} resizeMode="contain"
            onError={() => { closeImage(); notify('无法打开图片原件'); }}/>
        </Pressable>
      </Modal>}
    </View>
  );
}

const s = StyleSheet.create({
  fill:{flex:1},
  content:{paddingVertical:10},
  footer:{minHeight:44,alignItems:'center',justifyContent:'center'},
  unread:{position:'absolute',bottom:8,alignSelf:'center',borderWidth:1,borderRadius:18,
    paddingHorizontal:14,paddingVertical:8},
  preview:{flex:1,backgroundColor:'black'},
});
