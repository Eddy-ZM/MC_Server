package dev.mcws.client;

import com.google.gson.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.function.Consumer;

/** Headless protocol vectors; never creates Minecraft or connects to a server. */
public final class SelectorSessionTest {
    private static int checks;
    private static final String NONCE="0123456789abcdef0123456789abcdef";
    private static final class Ui implements SelectorSession.Ui {
        int changes,ready,disconnect;
        public void changed(boolean layout) {changes++;}
        public void ready() {ready++;}
        public void disconnect(String reason) {disconnect++;check(reason.length()<200);}
    }
    private static JsonObject value(String text) {return JsonParser.parseString(text).getAsJsonObject();}
    private static byte[] bytes(String text) {return text.getBytes(StandardCharsets.UTF_8);}
    private static String envelope(String type,String rest) {return "{\"v\":1,\"type\":\""+type+"\",\"nonce\":\""+NONCE+"\""+rest+"}";}
    private static String catalog(int page,int pages,String world) {return envelope("catalog",",\"page\":"+page+",\"pages\":"+pages+",\"worlds\":["+world+"]");}
    private static String world(String id,boolean available) {return "{\"id\":\""+id+"\",\"name\":\"朋友的世界 "+id+"\",\"available\":"+available+"}";}
    private static Consumer<byte[]> collect(List<JsonObject> replies) {return data->replies.add(value(new String(data,StandardCharsets.UTF_8)));}
    private static void check(boolean condition) {checks++;if (!condition) throw new AssertionError("check "+checks);}
    public static void main(String[] arguments) {
        Ui ui=new Ui();SelectorSession session=new SelectorSession(ui);List<JsonObject> first=new ArrayList<>(),second=new ArrayList<>(),wait1=new ArrayList<>(),wait2=new ArrayList<>(),ready=new ArrayList<>();
        session.receive(bytes(catalog(0,2,world("1",true))),collect(first));
        check(first.isEmpty());check(!session.complete());session.choose("1");check(!session.canConfirm());session.confirm();check(first.isEmpty());
        session.receive(bytes(catalog(1,2,world("2",false))),collect(second));
        check(session.complete());check(session.canConfirm());session.page(1);session.choose("2");check(session.chosen().equals("1"));check(!session.worlds().get(0).available());
        session.receive(bytes(envelope("wait",",\"message\":\"请选择需要进入的存档\",\"sequence\":1")),collect(wait1));
        check(!session.confirmed());check(wait1.isEmpty());check(session.canConfirm());
        session.receive(bytes(envelope("wait",",\"message\":\"请选择需要进入的存档\",\"sequence\":2")),collect(wait2));
        check(wait1.size()==1);check(wait1.get(0).get("sequence").getAsInt()==1);check(wait2.isEmpty());
        session.confirm();check(session.confirmed());check(first.size()==1 && second.size()==1);
        check(first.get(0).equals(second.get(0)));check(first.get(0).get("world_id").getAsString().equals("1"));check(wait2.isEmpty());
        session.confirm();check(first.size()==1);session.receive(bytes(envelope("ready","")),collect(ready));
        check(wait2.size()==1 && wait2.get(0).get("sequence").getAsInt()==2);check(ready.size()==1);check(!ready.get(0).has("sequence"));check(ui.ready==1 && ui.disconnect==0 && session.closed());

        Ui cancelled=new Ui();SelectorSession cancel=new SelectorSession(cancelled);List<JsonObject> cancelledReplies=new ArrayList<>();
        cancel.receive(bytes(catalog(0,1,world("1",true))),collect(cancelledReplies));cancel.cancel();cancel.cancel();
        check(cancelledReplies.size()==1);check(cancelledReplies.get(0).get("type").getAsString().equals("cancel"));check(cancelled.disconnect==1);

        List<byte[]> invalid=List.of(
            bytes(catalog(0,1,world("1",true)).replace("\"v\":1","\"v\":2")),
            bytes(catalog(0,1,world("1",true)).replace("\"v\":1","\"v\":1,\"v\":1")),
            bytes(catalog(0,1,world("1",true)).replace("\"available\":true","\"available\":\"true\"")),
            bytes(catalog(0,1,world("0",true))),bytes(catalog(1,1,world("1",true))),bytes(catalog(0,17,world("1",true))),
            bytes(catalog(0,1,world("1",true))+"{}"),bytes(catalog(0,1,world("1",true)).replace("\"worlds\":[","\"unknown\":0,\"worlds\":[")),
            bytes("[".repeat(100)+"0"+"]".repeat(100)),new byte[]{(byte)0xc3,(byte)0x28},new byte[SelectorSession.MAX_BYTES+1],
            bytes(envelope("ready","")),bytes(catalog(0,1,world("1",true)+","+world("1",true)))
        );
        for (byte[] data:invalid) {
            Ui failed=new Ui();SelectorSession bad=new SelectorSession(failed);bad.receive(data,reply->{});
            check(failed.disconnect==1);check(failed.ready==0 && bad.closed());
        }
        Ui wrong=new Ui();SelectorSession nonce=new SelectorSession(wrong);
        nonce.receive(bytes(catalog(0,1,world("1",true))),reply->{});
        nonce.receive(bytes(envelope("wait",",\"message\":\"等待\",\"sequence\":1").replace(NONCE,"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")),reply->{});
        check(wrong.disconnect==1);
        Ui replayed=new Ui();SelectorSession replay=new SelectorSession(replayed);List<JsonObject> replies=new ArrayList<>();
        replay.receive(bytes(catalog(0,1,world("1",true))),collect(replies));
        String wait=envelope("wait",",\"message\":\"正在启动\",\"sequence\":1");
        replay.receive(bytes(wait),collect(replies));replay.receive(bytes(wait),collect(replies));check(replayed.disconnect==1);
        check(replies.stream().allMatch(item->item.get("type").getAsString().equals("cancel")));
        System.out.println(checks+" login selector protocol checks passed; no GUI/world/network created");
    }
}
