import React, {useState} from 'react';
import {Image, StyleSheet, Text, TouchableOpacity, View} from 'react-native';

function badges(message) {
  const meta = message.meta || {};
  return [
    meta.unanswered && '未获答复（已中断）',
    meta.no_reply && '本批没有可回复的内容',
    meta.image_status === 'failed' && '图片未能识别',
    meta.image_status === 'pending' && '图片识别中…',
    message.read_only && '只读旧记录',
  ].filter(Boolean).join(' · ');
}

function Thumbnail({media, preview, theme}) {
  const [brokenUri, setBrokenUri] = useState(null);
  if (!media?.uri || media.uri === brokenUri) {
    return <Text style={{color:theme.bubbleText}}>图片原件缺失或无法预览</Text>;
  }
  const aspect = media.width && media.height ? media.width / media.height : 1;
  const size = {width:Math.min(190, 190 * aspect), height:Math.min(190, 190 / aspect)};
  return (
    <TouchableOpacity accessibilityRole="imagebutton" accessibilityLabel="查看原图"
      onPress={() => preview(media.uri)}>
      <Image source={{uri:media.uri}} resizeMode="contain" style={[s.thumbnail, size]}
        onError={() => setBrokenUri(media.uri)}/>
    </TouchableOpacity>
  );
}

export default function Message({item, theme, avatar, playing, onPlay, preview}) {
  if (item.role === 'system' || item.kind === 'call') {
    return <Text style={[s.system,{color:theme.inputText}]}>{item.content || '通话记录'}</Text>;
  }
  const user = item.role === 'user';
  const image = item.kind === 'image' || item.media?.kind === 'image';
  const voice = item.kind === 'voice' || item.media?.kind === 'audio';
  const label = badges(item);
  const content = item.kind === 'image' ? '' : item.content || (voice ? '语音' : '');
  const audio = playing || item.replay;
  const photo = user
    ? avatar ? {uri:avatar} : require('./assets/user_icon.png')
    : require('./assets/tianyi_icon.png');
  return (
    <View style={[s.row, user && s.user]}>
      <Image source={photo} style={s.avatar}/>
      <View style={[s.bubble, user ? s.userBubble : s.botBubble,
        {backgroundColor:user ? theme.userBubble : theme.botBubble}]}>
        {image && <Thumbnail media={item.media} preview={preview} theme={theme}/>}
        {!!content && <Text selectable style={[s.text,{color:theme.bubbleText}]}>{content}</Text>}
        {voice && !audio && <Text style={{color:theme.bubbleText}}>语音原件不可用</Text>}
        {!!label && <Text style={[s.badge,{color:theme.bubbleText}]}>{label}</Text>}
      </View>
      {audio && <TouchableOpacity style={s.control} accessibilityRole="button"
        accessibilityLabel={playing ? '停止播放' : '重播语音'} onPress={() => onPlay(item)}>
        <Image style={s.icon} resizeMode="contain" source={playing
          ? require('./assets/stop_agent_msg.png') : require('./assets/play_agent_msg.png')}/>
      </TouchableOpacity>}
    </View>
  );
}

const s = StyleSheet.create({
  row:{flexDirection:'row',alignItems:'center',paddingHorizontal:6,paddingVertical:5,gap:4},
  user:{flexDirection:'row-reverse'},
  avatar:{width:32,height:32,borderRadius:16,alignSelf:'flex-end'},
  bubble:{maxWidth:'74%',flexShrink:1,paddingHorizontal:15,paddingVertical:10,borderRadius:10,gap:5},
  userBubble:{borderBottomRightRadius:2},
  botBubble:{borderBottomLeftRadius:2},
  text:{fontSize:16},
  badge:{fontSize:12,opacity:0.8},
  system:{textAlign:'center',paddingHorizontal:24,paddingVertical:5,fontSize:14,opacity:0.8},
  thumbnail:{borderRadius:8,maxWidth:'100%'},
  control:{width:40,height:44,alignItems:'center',justifyContent:'center'},
  icon:{width:32,height:32},
});
