package dev.ziwen.mcws.test;

import com.google.gson.*;
import dev.ziwen.mcws.client.ProtocolState;
import java.nio.charset.StandardCharsets;
import java.util.*;

public final class ProtocolStateTest {
    static final Gson JSON=new Gson();static final String NONCE="0123456789abcdef0123456789abcdef";static int checks;
    static void check(boolean value,String why){if(!value)throw new AssertionError(why);checks++;}
    static final class Host implements ProtocolState.Host {int ready,closed,changed;String reason;public void execute(Runnable run){run.run();}public void changed(ProtocolState state){changed++;}public void ready(){ready++;}public void close(String text){closed++;reason=text;}}
    static final class Reply implements ProtocolState.Reply {final List<JsonObject> replies=new ArrayList<JsonObject>();public void send(byte[] bytes){replies.add(new JsonParser().parse(new String(bytes,StandardCharsets.UTF_8)).getAsJsonObject());}int size(){return replies.size();}JsonObject value(){return replies.get(replies.size()-1);}}
    static JsonObject base(String type){JsonObject result=new JsonObject();result.addProperty("v",1);result.addProperty("type",type);result.addProperty("nonce",NONCE);return result;}
    static JsonObject catalog(int page,int pages,String id,boolean available){JsonObject value=base("catalog");value.addProperty("page",page);value.addProperty("pages",pages);JsonArray rows=new JsonArray();JsonObject row=new JsonObject();row.addProperty("id",id);row.addProperty("name","朋友的世界 "+id);row.addProperty("available",available);rows.add(row);value.add("worlds",rows);return value;}
    static JsonObject waitFor(int sequence){JsonObject value=base("wait");value.addProperty("sequence",sequence);value.addProperty("message","正在等待存档就绪");return value;}
    static Reply receive(ProtocolState state,JsonObject value){Reply reply=new Reply();state.receive(JSON.toJson(value).getBytes(StandardCharsets.UTF_8),reply);return reply;}
    static void malformed(byte[] value){Host host=new Host();ProtocolState state=new ProtocolState(host);Reply reply=new Reply();state.receive(value,reply);check(host.closed==1&&host.ready==0&&state.ended(),"Invalid payload must disconnect safely");check(reply.size()==0,"Malformed data must not produce a selection");}
    public static void main(String[] args){
        Host host=new Host();ProtocolState state=new ProtocolState(host);
        Reply page1=receive(state,catalog(1,2,"2",true));state.choose("2");check(!state.chosen()&&page1.size()==0,"Incomplete catalog must not select");
        Reply page0=receive(state,catalog(0,2,"1",false));check(state.complete()&&state.worlds().get(0).id.equals("1"),"Catalog pages must retain canonical order");
        Reply before=receive(state,waitFor(0));check(before.size()==0&&!state.chosen(),"Wait before selection must keep chooser active and anchor held");
        state.choose("1");check(!state.chosen(),"Unavailable world must not be selected");state.choose("999");check(!state.chosen(),"Unknown world must not be selected");
        state.choose("2");check(state.chosen()&&page0.size()==1&&page1.size()==1,"Every pending catalog needs the same selection");
        check(page0.value().get("world_id").getAsString().equals("2")&&page1.value().get("world_id").getAsString().equals("2"),"Chosen world mismatch");
        check(page0.value().entrySet().size()==4&&!page0.value().has("uuid")&&!page0.value().has("token")&&!page0.value().has("host"),"Selection must contain no identity or endpoint secret");
        Reply wait1=receive(state,waitFor(1));check(before.size()==1&&before.value().get("sequence").getAsInt()==0&&wait1.size()==0,"Only the previous wait anchor may acknowledge");
        Reply duplicate=receive(state,waitFor(1));check(wait1.size()==0&&duplicate.size()==0,"Repeated current wait still must be held");
        Reply wait2=receive(state,waitFor(2));check(wait1.size()==1&&duplicate.size()==1&&wait2.size()==0,"Next wait releases all prior anchor transactions");
        Reply older=receive(state,waitFor(1));check(older.size()==1&&older.value().get("sequence").getAsInt()==1&&wait2.size()==0,"Late older wait cannot release current anchor");
        Reply ready=receive(state,base("ready"));check(wait2.size()==1&&ready.size()==1&&!ready.value().has("sequence"),"Ready must release held wait then acknowledge ready without a sequence");
        check(host.ready==1&&host.closed==0&&state.ended(),"Ready must resume the original connection");state.choose("2");check(page1.size()==1,"Clicking twice must not repeat a selection");
        Host cancelled=new Host();ProtocolState cancelState=new ProtocolState(cancelled);Reply cancelCatalog=receive(cancelState,catalog(0,1,"1",true));Reply cancelWait=receive(cancelState,waitFor(1));cancelState.cancel();
        check(cancelled.closed==1&&cancelCatalog.value().get("type").getAsString().equals("cancel")&&cancelWait.value().get("type").getAsString().equals("cancel"),"Cancel must cover all pending transactions");cancelState.cancel();check(cancelled.closed==1,"Cancel must be idempotent");
        malformed(new byte[16385]);malformed(new byte[]{(byte)0xc3,(byte)0x28});
        malformed(("{\"v\":1,\"v\":1,\"type\":\"ready\",\"nonce\":\""+NONCE+"\"}").getBytes(StandardCharsets.UTF_8));
        String nested="0";for(int i=0;i<12;i++)nested="["+nested+"]";malformed(nested.getBytes(StandardCharsets.UTF_8));
        JsonObject wrongVersion=catalog(0,1,"1",true);wrongVersion.addProperty("v",1.0);malformed(JSON.toJson(wrongVersion).getBytes(StandardCharsets.UTF_8));
        JsonObject badNonce=catalog(0,1,"1",true);badNonce.addProperty("nonce","wrong");malformed(JSON.toJson(badNonce).getBytes(StandardCharsets.UTF_8));
        Host changedNonce=new Host();ProtocolState nonceState=new ProtocolState(changedNonce);receive(nonceState,catalog(0,1,"1",true));JsonObject mismatch=waitFor(1);mismatch.addProperty("nonce","aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa");receive(nonceState,mismatch);check(changedNonce.closed==1,"Connection nonce may not change");
        Host duplicateHost=new Host();ProtocolState duplicateState=new ProtocolState(duplicateHost);receive(duplicateState,catalog(0,2,"1",true));receive(duplicateState,catalog(1,2,"1",true));check(duplicateHost.closed==1,"Catalog may not duplicate a world ID");
        Host tooEarly=new Host();ProtocolState earlyState=new ProtocolState(tooEarly);receive(earlyState,base("ready"));check(tooEarly.closed==1&&tooEarly.ready==0,"Ready before selecting must not load a world");
        Host broken=new Host();ProtocolState brokenState=new ProtocolState(broken);brokenState.receive(JSON.toJson(catalog(0,1,"1",true)).getBytes(StandardCharsets.UTF_8),new ProtocolState.Reply(){public void send(byte[] value){throw new IllegalStateException("fixture closed transport");}});brokenState.choose("1");check(broken.closed==1,"Closed transport during selection must not crash Minecraft");
        System.out.println("MCWS client protocol checks passed: "+checks);
    }
}
