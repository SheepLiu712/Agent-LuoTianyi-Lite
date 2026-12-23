import React, {useEffect, useRef, useState} from 'react';
import {Image, Keyboard, StyleSheet, Text, TextInput, TouchableOpacity, View} from 'react-native';
import {useSafeAreaInsets} from 'react-native-safe-area-context';
import {invoke} from '../runtime';

export default function InputBar({models, theme, openSettings, pickImage, notify}) {
  const insets = useSafeAreaInsets();
  const [keyboard, setKeyboard] = useState(Keyboard.isVisible());
  const [draft, setDraft] = useState('');
  const [height, setHeight] = useState(44);
  const [sending, setSending] = useState(false);
  const [picking, setPicking] = useState(false);
  const busy = useRef(false);
  const chatReady = !!models?.purposes?.chat?.ready;
  const imageReady = chatReady && !!models?.purposes?.image?.ready;
  const canSend = !!draft.trim() && chatReady && !sending;

  useEffect(() => {
    const shown = Keyboard.addListener('keyboardDidShow', () => setKeyboard(true));
    const hidden = Keyboard.addListener('keyboardDidHide', () => setKeyboard(false));
    return () => { shown.remove(); hidden.remove(); };
  }, []);

  function change(text) {
    setDraft(text);
    invoke('input_state', {state:'typing'}).catch(error => notify(error.message));
  }

  async function send() {
    if (!canSend || busy.current) return;
    busy.current = true;
    setSending(true);
    setDraft('');
    try {
      await invoke('send_text', {text:draft.trim()});
    } catch (error) {
      setDraft(current => current ? draft + '\n' + current : draft);
      notify(error.message);
    } finally {
      busy.current = false;
      setSending(false);
    }
  }

  async function selectImage() {
    if (!imageReady) {
      notify(chatReady ? '请先配置图片理解模型' : '请先配置聊天模型');
      openSettings();
      return;
    }
    if (picking) return;
    setPicking(true);
    try { await pickImage(); }
    catch (error) { notify(error.message); }
    finally { setPicking(false); }
  }

  return (
    <View style={[s.container,{paddingBottom:keyboard ? 8 : Math.max(insets.bottom,10),
      backgroundColor:theme.inputBar,borderTopColor:theme.border}]}>
      {chatReady ? <TextInput accessibilityLabel="消息输入框" multiline value={draft}
        style={[s.input,{color:theme.inputText,backgroundColor:theme.inputBackground,
          height:Math.min(120,Math.max(44,height))}]}
        placeholder="给天依发消息..." placeholderTextColor={theme.placeholder}
        onChangeText={change}
        onContentSizeChange={e => setHeight(e.nativeEvent.contentSize.height)}/>
        : <TouchableOpacity accessibilityRole="button" style={[s.configure,{backgroundColor:theme.inputBackground}]}
            onPress={openSettings}>
            <Text style={{color:theme.accent}}>点此配置聊天模型</Text>
          </TouchableOpacity>}
      <TouchableOpacity accessibilityRole="button" accessibilityLabel={imageReady ? '发送图片' : '配置图片理解模型'}
        style={s.button} disabled={picking} onPress={selectImage}>
        <Image style={s.icon} source={imageReady && !picking
          ? require('./assets/image_button_activate.png') : require('./assets/image_button_un.png')}/>
      </TouchableOpacity>
      <TouchableOpacity accessibilityRole="button" accessibilityLabel="发送文字"
        style={s.button} onPress={send} disabled={!canSend}>
        <Image style={s.icon} source={canSend
          ? require('./assets/send_button_activate.png') : require('./assets/send_button_un.png')}/>
      </TouchableOpacity>
    </View>
  );
}

const s = StyleSheet.create({
  container:{flexDirection:'row',alignItems:'center',padding:10,borderTopWidth:1,gap:8},
  input:{flex:1,minWidth:0,borderRadius:20,paddingHorizontal:15,paddingVertical:10,textAlignVertical:'top'},
  configure:{flex:1,minHeight:44,borderRadius:20,paddingHorizontal:15,justifyContent:'center'},
  button:{width:40,height:44,alignItems:'center',justifyContent:'center'},
  icon:{width:30,height:30},
});
