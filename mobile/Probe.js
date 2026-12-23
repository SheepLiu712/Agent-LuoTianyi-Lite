import React, {useEffect, useRef, useState} from 'react';
import {requireNativeModule} from 'expo';
import {ImageBackground, Pressable, ScrollView, StatusBar, StyleSheet, Text, View, useWindowDimensions} from 'react-native';
import {WebView} from 'react-native-webview';

const runtime = requireNativeModule('LiteRuntime');
const root = 'file:///android_asset/public/live2d/';
const source = {uri:root + 'live2d.html'};

function Row({label, value}) {
  return <View style={s.row}><Text style={s.label}>{label}</Text>
    <Text selectable style={[s.value, !value && s.muted]}>{value || '检测中…'}</Text></View>;
}

function Probe() {
  const web = useRef(null);
  const busy = useRef(false);
  const [model, setModel] = useState('');
  const [result, setResult] = useState(null);
  const [error, setError] = useState('');
  const [sound, setSound] = useState('点按天依或下方按钮');
  const [network, setNetwork] = useState('未连接');
  const [playing, setPlaying] = useState(false);
  const [checking, setChecking] = useState(false);
  const height = useWindowDimensions().height;

  useEffect(() => {
    const expression = runtime.addListener("onExpression", ({name}) => {
      web.current?.injectJavaScript("window.setExpression?.(" + JSON.stringify(name) + ");true;");
    });
    const listener = runtime.addListener('onLevel', ({value}) => {
      web.current?.injectJavaScript('window.setMouthOpenY?.(' + (value || -1) + ');true;');
    });
    runtime.probe().then(r => setResult({...r,...JSON.parse(r.data)})).catch(e => setError(e.message));
    return () => { listener.remove(); expression.remove(); };
  }, []);

  async function play() {
    if (!result || busy.current) return;
    busy.current = true;
    setPlaying(true);
    setSound('正在播放…');
    try {
      const r = await runtime.speak();
      setSound(r.chunks + ' 包 · 末包前已播 ' + r.early + ' 帧 · 共 ' + r.played + ' 帧');
    } catch(e) { setSound(e.message); }
    finally {
      web.current?.injectJavaScript("window.setExpression?.('normal'); true;");
      busy.current = false;
      setPlaying(false);
    }
  }

  async function connect() {
    setChecking(true);
    setNetwork('正在连接…');
    try { setNetwork(await runtime.network()); }
    catch(e) { setNetwork(e.message); }
    finally { setChecking(false); }
  }

  function message(e) {
    const item = JSON.parse(e.nativeEvent.data);
    if (item.type === 'modelLoaded') setModel(item.success ? '已就绪' : String(item.error));
    if (item.type === 'touch') play();
  }

  return <View style={s.page}>
    <StatusBar translucent backgroundColor="transparent" barStyle="dark-content"/>
    <ImageBackground style={{height:height * 0.4, paddingTop:StatusBar.currentHeight}}
        source={require('./assets/live2d/backgrounds/bg2.jpg')}>
      <WebView ref={web} source={source} originWhitelist={[root]}
        onShouldStartLoadWithRequest={r => r.url === source.uri}
        allowFileAccess allowFileAccessFromFileURLs allowUniversalAccessFromFileURLs={false}
        style={{backgroundColor:'transparent'}} onMessage={message}
        onError={e=>setModel(e.nativeEvent.description)} />
    </ImageBackground>
    <ScrollView contentContainerStyle={s.body}>
      <Text style={s.title}>天依 Lite · 技术验证</Text>
      <Text style={s.detail}>{result?.device || 'Android'}　/　阶段 0</Text>
      {error ? <Text selectable style={s.error}>{error}</Text> : null}
      <View style={s.card}>
        <Row label="Live2D" value={model}/>
        <Row label="本机运行" value={result && 'Python ' + result.python + ' · SQLite ' + result.sqlite}/>
        <Row label="读写测试" value={result && '照片方向、双库及快照通过'}/>
        <Row label="向量扫描" value={result && '千条 ' + result.ms[0] + ' ms · 万条 ' + result.ms[1] + ' ms'}/>
        <Row label="音频流" value={sound}/>
        <Row label="网络" value={network}/>
      </View>
      <View style={s.buttons}>
        <Pressable disabled={!result || playing} onPress={play} style={[s.action,(!result||playing)&&s.disabled]}>
          <Text style={s.primary}>{playing?'播放中…':'▶  试听分块语音'}</Text></Pressable>
        <Pressable disabled={!result || checking} onPress={connect} style={[s.action,s.secondary]}>
          <Text style={s.label}>测试网络</Text></Pressable>
      </View>
      <Text style={s.note}>使用随包录音和测试向量，无需密钥。仅在点击网络测试时连接 PyPI 和 echo.websocket.org，发送固定测试文本。</Text>
    </ScrollView>
  </View>;
}

const s = StyleSheet.create({
  page:{flex:1,backgroundColor:'#f2f8fc'}, body:{padding:18,paddingBottom:56},
  title:{fontSize:22,fontWeight:'700',color:'#153951'},detail:{fontSize:13,color:'#587589',marginTop:4},
  card:{backgroundColor:'white',borderRadius:18,paddingHorizontal:16,paddingVertical:9,marginVertical:14},
  row:{flexDirection:'row',paddingVertical:7,alignItems:'center'},
  label:{fontSize:14,color:'#265775',fontWeight:'600'}, value:{flex:1,textAlign:'right',fontSize:13,color:'#116d78',marginLeft:8},
  muted:{color:'#758793'},error:{color:'#9e2533'},buttons:{flexDirection:'row',gap:12},
  action:{flex:1.5,borderRadius:16,backgroundColor:'#126f9c',alignItems:'center',justifyContent:'center',minHeight:48},
  secondary:{flex:1,backgroundColor:'#dceefa'},disabled:{opacity:0.5},primary:{fontSize:15,fontWeight:'600',color:'white'},
  note:{fontSize:12,lineHeight:19,color:'#647e91',marginTop:12}
});
export default Probe;
