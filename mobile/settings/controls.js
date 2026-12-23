import React, {createContext, useContext} from 'react';
import {Modal, Pressable, ScrollView, StyleSheet, Switch, Text, TextInput, View} from 'react-native';
import Ionicons from '@expo/vector-icons/Ionicons';

export const SettingsContext = createContext(null);
export const useSettings = () => useContext(SettingsContext);

// 与双端 app/shared/ui/theme.ts 及 SettingsHeader 对齐。
export const light = {
  root:'#fff', surface:'#fff', card:'#f4f8fb', border:'#d9e1e8',
  text:'#243447', soft:'#4b5967', muted:'#7b8794', accent:'#1674a3', selected:'#dff3ff', danger:'#b63333',
};
export const night = {
  root:'#0f1419', surface:'#18202a', card:'#202a34', border:'#2e3946',
  text:'#eef4f8', soft:'#c6d0da', muted:'#9aa8b7', accent:'#bdeeff', selected:'#12384b', danger:'#ff9a9a',
};

export function Caption({children, error}) {
  const {theme} = useSettings();
  return <Text selectable style={{fontSize:14, lineHeight:21, color:error ? theme.danger : theme.soft}}>{children}</Text>;
}

export function Section({title, help, children}) {
  const {theme, dialog} = useSettings();
  return <View style={[styles.card, {backgroundColor:theme.card}]}>
    {title && <View style={styles.row}>
      <Text accessibilityRole="header" style={[styles.heading,{color:theme.text}]}>{title}</Text>
      {!!help && <Pressable accessibilityRole="button" accessibilityLabel={title + '说明'} hitSlop={8}
        onPress={()=>dialog({title,text:help})}>
        <Ionicons name="help-circle-outline" size={23} color={theme.accent}/>
      </Pressable>}
    </View>}
    {children}
  </View>;
}

export function Button({label, onPress, primary, danger, disabled, inline = false}) {
  const {theme, busy} = useSettings();
  const inactive = busy || disabled;
  return <Pressable accessibilityLabel={label} accessibilityRole="button" disabled={inactive}
    accessibilityState={{disabled:!!inactive}} onPress={onPress}
    style={({pressed})=>[styles.button, {
      backgroundColor:primary ? '#1477a9' : inline ? 'transparent' : theme.selected,
      opacity: inactive ? 0.45 : pressed ? 0.7 : 1,
    }]}>
    <Text style={[styles.action,{color:danger ? theme.danger : primary ? 'white' : theme.accent}]}>{label}</Text>
  </Pressable>;
}

export function Field({label, secret, ...props}) {
  const {theme, busy} = useSettings();
  return <View style={{gap:6}}>
    <Text style={{fontSize:15, color:theme.soft}}>{label}</Text>
    <TextInput accessibilityLabel={label} editable={!busy} autoCapitalize="none" autoCorrect={false}
      placeholderTextColor={theme.muted} secureTextEntry={!!secret} importantForAutofill={secret ? 'no' : 'auto'}
      style={[styles.field,{backgroundColor:theme.root, borderColor:theme.border, color:theme.text},
        props.multiline && {minHeight:90,textAlignVertical:'top'}]} {...props}/>
  </View>;
}

export function Toggle({label, value, onChange, disabled}) {
  const {theme, busy} = useSettings();
  return <View style={[styles.row,{minHeight:44}]}>
    <Text style={{flex:1, fontSize:16, color:theme.text}}>{label}</Text>
    <Switch accessibilityLabel={label} value={!!value} onValueChange={onChange} disabled={!!disabled || busy}
      trackColor={{true:'#66bde8',false:theme.muted}} thumbColor="white"/>
  </View>;
}

export function Choices({choices, value, onChange}) {
  const {theme, busy} = useSettings();
  return <View style={styles.wrap}>
    {choices.map(([id,label])=>{
      const selected = value === id;
      return <Pressable key={id} accessibilityLabel={label} accessibilityRole="radio"
        accessibilityState={{checked:selected}} disabled={busy}
        onPress={()=>onChange(id)} style={[styles.choice,{backgroundColor:selected ? theme.selected : theme.root}]}>
        <Ionicons name={selected ? 'radio-button-on' : 'radio-button-off'} size={17}
          color={selected ? theme.accent : theme.muted}/>
        <Text style={{fontSize:15,flexShrink:1,color:selected ? theme.accent : theme.text}}>{label}</Text>
      </Pressable>;
    })}
  </View>;
}

export function InfoDialog({data, hide}) {
  const {theme} = useSettings();
  if (!data) return null;
  return <Modal transparent visible animationType="fade" onRequestClose={hide}>
    <View style={styles.scrim}>
      <View style={[styles.dialog,{backgroundColor:theme.surface}]} accessibilityViewIsModal>
        <Text style={[styles.heading,{color:theme.text}]}>{data.title}</Text>
        <ScrollView style={{flexShrink:1}}>
          <Text style={{color:theme.text, fontSize:16,lineHeight:25}}>{data.text}</Text>
        </ScrollView>
        {data.confirm && <Button primary label={data.action || '确认'} onPress={()=>{hide(); data.confirm();}}/>}
        {data.alternative && <Button label={data.alternative.label} onPress={()=>{hide();data.alternative.run();}}/>}
        <Button label={data.confirm ? '取消' : '确定'} onPress={hide} primary={!data.confirm} inline={!!data.confirm}/>
      </View>
    </View>
  </Modal>;
}

export const styles = StyleSheet.create({
  row:{flexDirection:'row',alignItems:'center',gap:10},
  wrap:{flexDirection:'row',flexWrap:'wrap',alignItems:'center',gap:8},
  heading:{fontSize:18,fontWeight:'700',flexShrink:1},
  card:{gap:12,marginTop:16,padding:16,borderRadius:16},
  field:{borderRadius:10,borderWidth:1,minHeight:46,paddingHorizontal:12,paddingVertical:10,fontSize:16},
  action:{fontSize:15,fontWeight:'600',textAlign:'center'},
  button:{alignItems:'center',justifyContent:'center',minHeight:44,paddingHorizontal:12,paddingVertical:9,borderRadius:11},
  choice:{alignItems:'center',flexDirection:'row',gap:6,borderRadius:11,paddingHorizontal:10,minHeight:44},
  scrim:{flex:1,backgroundColor:'rgba(0,0,0,0.44)',alignItems:'center',justifyContent:'center',padding:22},
  dialog:{width:'100%', maxWidth:460, maxHeight:'85%', padding:20, borderRadius:18, gap:12},
});
