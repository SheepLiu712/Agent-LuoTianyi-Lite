import React, {useEffect,useRef,useState} from 'react';
import {Image, ImageBackground, Pressable, Text, View} from 'react-native';
import {WebView} from 'react-native-webview';
import {invoke} from './runtime';

const root='file:///android_asset/public/live2d/';
const source={uri:root+'live2d.html'};
const bubbles=[require('./assets/thinking_bubble1.png'),require('./assets/thinking_bubble2.png'),require('./assets/thinking_bubble3.png')];

function Thinking(){
  const [i,set]=useState(0);
  useEffect(()=>{const id=setInterval(()=>set(j=>(j+1)%3),330);return ()=>clearInterval(id);},[]);
  return <Image source={bubbles[i]} style={{position:'absolute',top:24,right:'14%',width:60,height:46,resizeMode:'contain'}}/>;
}

export default function Stage({height,open,thinking,dark,notify,web,unread,lyrics}){
  const [loaded,setLoaded]=useState(false);
  function message(e) {
    const data=JSON.parse(e.nativeEvent.data);
    if(data.type==='modelLoaded'){
      setLoaded(data.success);
      if(!data.success)notify('天依模型加载失败');
    }
    if(data.type==='touch')invoke('touch',{area:data.touchArea?.[0] || 'default'}).catch(err=>notify(err.message));
  }
  return <ImageBackground source={require('./assets/live2d/backgrounds/bg2.jpg')} style={{height}}>
    <WebView ref={web} source={source} originWhitelist={[root]} allowFileAccess allowFileAccessFromFileURLs
      onShouldStartLoadWithRequest={request=>request.url===source.uri} allowUniversalAccessFromFileURLs={false}
      style={{backgroundColor:'transparent'}} onMessage={message} onError={()=>notify('角色资源加载失败')}/>
    {dark && <View pointerEvents="none" style={{position:'absolute',inset:0,backgroundColor:'#0e163730'}}/>}
    {!loaded && <Text style={{position:'absolute',alignSelf:'center',top:'50%',color:'#244865'}}>天依正在过来…</Text>}
    <Pressable accessibilityLabel="打开菜单" onPress={open} style={{position:'absolute',top:12,left:12,borderRadius:20,
      backgroundColor:'#ffffffcc',padding:9}}><Image source={require('./assets/menu.png')} style={{width:22,height:22,tintColor:'#233956'}}/>
      {unread>0 && <View style={{position:'absolute',right:1,top:1,width:10,height:10,borderRadius:5,backgroundColor:'#e4556d'}}/>}
    </Pressable>
    {thinking && <Thinking/>}
    {!!lyrics && <Text style={{position:'absolute',bottom:6,alignSelf:'center',backgroundColor:'#0009',color:'white',padding:6}}>{lyrics}</Text>}
  </ImageBackground>;
}
