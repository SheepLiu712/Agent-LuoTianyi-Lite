import React, {useState} from 'react';
import {View} from 'react-native';
import {invoke} from '../runtime';
import {Button, Caption, Choices, Field, Section, Toggle, styles, useSettings} from './controls';

const FLASH = 'qwen-audio-3.1-tts-flash';
const NEXT = 'qwen-audio-3.1-tts-next';
const MODE = [['one','OneKey'],['detail','详细配置']];
const VOICE = '同意向百炼发送台词和随包参考音频。Flash 会在首次使用时注册活泼独白音色，音色由云端保留，匹配时直接复用。Next 每次合成都会上传参考音频。验证、注册和朗读可能计费。撤销授权不会删除已注册的云端音色。';
const ONE = '覆盖当前六类配置和密钥，开启图片理解、主动发言和长期回忆。聊天、图片和个人记忆将按用途发给百炼北京地域的模型，可能产生费用。已有有效索引会复用，否则将上传历史材料建立索引。';
const ROUTES = ['chat','function','image','embedding','rerank'];

function status(item) {
  if (!item.ready) return item.reason || '未配置';
  if (item.verified) return '已验证';
  return item.verification_message ? '已配置 · 上次结果 ' + item.verification_message : '已配置 · 未验证';
}

function OneKey() {
  const {snapshot, dialog, run} = useSettings();
  const [key,setKey] = useState('');
  const [space,setSpace] = useState(snapshot.models.one_key.workspace_id || '');
  function activate(workspace) {
    run(async()=>{
      const api_key = key.trim();
      setKey('');
      await invoke('save_one_key',{api_key,workspace_id:workspace,activate:true});
      setSpace(workspace);
    });
  }
  function request() {
    const ws = space.trim();
    dialog({
      title:'确认一键启用',
      text:ONE + '\n\n' + (ws ? '同时启用自动朗读。' + VOICE : '未填写业务空间，将关闭朗读并清除旧朗读配置。'),
      action:ws ? '同意上传并启用' : '确认启用',
      confirm:()=>activate(ws),
      alternative:ws ? {label:'不启用朗读，清除旧朗读配置',run:()=>activate('')} : undefined,
    });
  }
  return <Section title="百炼一键配置" help={ONE + '\n\n填写北京地域的服务密钥。密钥保存在设备上，保存后不回显。业务空间只用于朗读，不填写时会跳过朗读。'}>
    <Field label="百炼 API Key" secret value={key} placeholder="输入北京地域的密钥" onChangeText={setKey}/>
    <Field label="业务空间编号" value={space} placeholder="选填，留空跳过朗读" onChangeText={setSpace}/>
    <Button primary label="一键启用" disabled={!key.trim()} onPress={request}/>
  </Section>;
}

function ModelStatus({purpose}) {
  const {snapshot, dialog, run} = useSettings();
  const item = snapshot.models.purposes[purpose];
  const needsConsent = purpose === 'tts' && !snapshot.settings.tts_consent;
  const label = item.label.split('（')[0];
  return <View style={{gap:6}}>
    <Caption>{label} · {status(item)}</Caption>
    {needsConsent && item.ready && <Caption>请先允许上传台词和参考音频。</Caption>}
    <View style={styles.wrap}>
      <Button label="验证已保存配置" disabled={!item.ready || needsConsent}
        onPress={()=>dialog({
          title:'验证' + label, text:'将向已保存的服务发送测试内容，可能计费。' + (purpose === 'tts' ? VOICE : ''),
          action:'开始验证',
          confirm:()=>run(async()=>{
            const result = await invoke('verify_model',{purpose});
            return result.message;
          }),
        })}/>
      {item.has_key && <Button label="清除密钥" inline danger onPress={()=>dialog({
        title:'清除' + label + '密钥', text:'仅清除这项用途的本机密钥和验证状态。',action:'清除',
        confirm:()=>run(()=>invoke('clear_model_key',{purpose})),
      })}/>}
    </View>
  </View>;
}

function Manual({purpose, voiceQuick = false}) {
  const {snapshot,dialog,run} = useSettings();
  const item = snapshot.models.purposes[purpose];
  const tts = purpose === 'tts';
  const [key,setKey] = useState('');
  const [model,setModel] = useState(voiceQuick ? FLASH : item.model);
  const [address,setAddress] = useState(item.base_url || '');
  const [space,setSpace] = useState(snapshot.models.one_key.workspace_id || '');
  const [dimensions,setDimensions] = useState(String(item.extra.dimensions ?? 1024));
  const addressChanged = tts ? snapshot.models.one_key.workspace_id !== space.trim()
    : item.base_url_editable && item.base_url !== address.trim();
  const missingKey = (addressChanged || !item.has_key) && !key.trim();
  const title = voiceQuick ? '百炼流式朗读' : item.label.split('（')[0];

  function save() {
    const fields = {purpose,model:model.trim(),api_key:key.trim()};
    if (item.base_url_editable) fields.base_url = address.trim();
    if (tts) fields.workspace_id = space.trim();
    if (purpose === 'embedding') {
      if (!/^\d+$/.test(dimensions) || Number(dimensions)<64 || Number(dimensions)>4096) {
        dialog({title:'向量维度',text:'请输入 64 至 4096 之间的整数。'});
        return;
      }
      fields.extra = {dimensions:Number(dimensions)};
    }
    const commit = ()=>run(async()=>{
      setKey('');
      await invoke('save_manual_model',fields);
      if (voiceQuick) {
        await invoke('set_tts_consent',{consent:true});
        await invoke('set_auto_read',{enabled:true});
      }
      return voiceQuick ? '已启用 Flash，将在验证或首次朗读时注册或复用音色。' : '已保存' + title + '配置';
    });
    if (voiceQuick) {
      dialog({title:'启用 Flash 朗读',text:'仅更新朗读用途并开启自动朗读。' + VOICE,
        action:'同意并启用',confirm:commit});
    } else if (addressChanged && item.has_key) {
      dialog({title:'更改服务地址',text:'原地址的密钥会被清除，不会带到新的服务地址。',action:'确认保存',confirm:commit});
    } else commit();
  }

  return <Section title={title} help={item.usage + '\n\n密钥保存后不再显示，服务地址不变时可留空沿用。更换地址需重新填写。仅验证已保存的配置，验证可能产生费用。'}>
    {item.base_url_editable
      ? <Field label="服务地址" value={address} onChangeText={setAddress} keyboardType="url"/>
      : <Caption>阿里云百炼 · 北京</Caption>}
    {tts && <Field label="朗读业务空间编号" value={space} onChangeText={setSpace} placeholder="ws-…"/>}
    {!voiceQuick && (tts
      ? <Choices choices={[[FLASH,'Flash 流式'],[NEXT,'Next 整句']]} value={model} onChange={setModel}/>
      : <Field label="模型名称" value={model} onChangeText={setModel}/>)}
    {purpose === 'embedding' && <Field label="向量维度" value={dimensions}
      keyboardType="number-pad" onChangeText={setDimensions}/>}
    <Field label={title + ' API Key'} secret value={key} onChangeText={setKey}
      placeholder={item.has_key && !addressChanged ? '已保存，留空沿用' : '输入服务密钥'}/>
    <Button primary label={voiceQuick ? '启用 Flash 朗读' : '保存' + title}
      disabled={!model.trim() || (tts && !space.trim()) || (voiceQuick && missingKey)}
      onPress={save}/>
    <ModelStatus purpose={purpose}/>
  </Section>;
}

function Reading() {
  const {snapshot,dialog,run} = useSettings();
  const {tts_consent, auto_read} = snapshot.settings;
  const setConsent = consent => run(()=>invoke('set_tts_consent',{consent}));
  const setRead = enabled => run(async()=>{
    if (enabled && !tts_consent) await invoke('set_tts_consent',{consent:true});
    await invoke('set_auto_read',{enabled});
  });
  return <Section title="朗读授权" help={VOICE + '\n\n关闭自动朗读不影响手动重播、点唱和本地触摸语音。'}>
    <Toggle label="允许上传台词和参考音频" value={tts_consent} onChange={yes=>yes
      ? dialog({title:'允许上传与注册音色',text:VOICE,confirm:()=>setConsent(true)})
      : setConsent(false)}/>
    <Toggle label="自动朗读文字回复" value={tts_consent && auto_read}
      disabled={!snapshot.tts.ready}
      onChange={enabled=>enabled && !tts_consent
        ? dialog({title:'开启自动朗读',text:VOICE,confirm:()=>setRead(true)})
        : setRead(enabled)}/>
  </Section>;
}

export default function Models() {
  const {snapshot} = useSettings();
  const [mode,setMode] = useState('one');
  const [reading,setReading] = useState('one');
  const [purpose,setPurpose] = useState('chat');
  const {purposes,one_key} = snapshot.models;
  const selected = purposes[purpose];
  return <>
    <Section title="模型配置" help="切换模式不会保存或覆盖配置。OneKey 配置六类用途，详细配置可以单独编辑、验证或清除密钥。">
      <Choices choices={MODE} value={mode} onChange={setMode}/>
    </Section>
    {mode === 'one' ? <>
      <OneKey/>
      <Section title="配置状态" help="已配置表示参数齐全。验证会向服务商发送测试内容。要编辑、验证或清除某个用途的密钥，请切换到详细配置。">
        {[...ROUTES,'tts'].map(k=><Caption key={k}>{purposes[k].label.split('（')[0]} · {status(purposes[k])}</Caption>)}
      </Section>
    </> : <>
      <Section title="模型用途">
        <Choices choices={ROUTES.map(k=>[k,purposes[k].label.split('（')[0]])}
          value={purpose} onChange={setPurpose}/>
      </Section>
      <Manual key={[purpose,selected.model,selected.base_url].join('|')} purpose={purpose}/>
    </>}
    <Section title="朗读配置" help="这里的 OneKey 只配置百炼 Flash 朗读，不会更改其他五类模型。详细配置可另选 Next 整句合成。">
      <Choices choices={MODE} value={reading} onChange={setReading}/>
    </Section>
    <Manual key={[reading,one_key.workspace_id,purposes.tts.model].join('|')} purpose="tts" voiceQuick={reading === 'one'}/>
    <Reading/>
  </>;
}
