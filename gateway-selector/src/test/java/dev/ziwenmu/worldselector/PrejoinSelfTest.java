package dev.ziwenmu.worldselector;

import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import com.velocitypowered.proxy.protocol.packet.PluginMessagePacket;
import io.netty.buffer.Unpooled;
import io.netty.channel.embedded.EmbeddedChannel;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CompletionStage;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;
import java.util.function.Consumer;

/** Protocol, connection ownership and the pre-world selection state machine. */
public final class PrejoinSelfTest {
    private static final String NONCE="a".repeat(32);
    private static int checks;
    private static void require(boolean condition,String message) {
        if (!condition) throw new AssertionError(message);checks++;
    }
    private static byte[] reply(String type,String extra) {
        return ("{\"v\":1,\"type\":\""+type+"\",\"nonce\":\""+NONCE+"\""+extra+"}").getBytes(StandardCharsets.UTF_8);
    }
    private static List<PrejoinProtocol.World> worlds(int count) {
        List<PrejoinProtocol.World> result=new ArrayList<>();
        for(int i=1;i<=count;i++)result.add(new PrejoinProtocol.World(Integer.toString(i),"世界 #"+i,true));return result;
    }
    private static void invalid(byte[] raw) {
        boolean rejected=false;
        try {PrejoinProtocol.reply(raw,NONCE);} catch(IllegalArgumentException expected){rejected=true;}
        require(rejected,"invalid/foreign selector response must fail closed");
    }
    private record Pending(JsonObject message,Consumer<byte[]> response) { }
    private static final class Wire implements PrejoinSession.Wire {
        final boolean modern;
        final List<Pending> pending=new ArrayList<>(),history=new ArrayList<>();
        boolean closed;
        Wire(boolean modern){this.modern=modern;}
        @Override public boolean modern(){return modern;}
        @Override public void send(byte[] raw,Consumer<byte[]> response){
            if(closed)throw new IllegalStateException();
            Pending value=new Pending(JsonParser.parseString(new String(raw,StandardCharsets.UTF_8)).getAsJsonObject(),response);
            history.add(value);if(modern)pending.add(value);
        }
        Pending first(String type){return pending.stream().filter(value->value.message().get("type").getAsString().equals(type)).findFirst().orElseThrow();}
        Pending last(String type){return history.stream().filter(value->value.message().get("type").getAsString().equals(type)).reduce((first,last)->last).orElseThrow();}
        void respond(Pending value,byte[] raw){require(pending.remove(value),"a login query is answered once");value.response().accept(raw);}
        @Override public void close(){closed=true;}
    }
    private static final class Controller implements PrejoinSession.Controller {
        int ensureCalls,authorizeCalls;
        final CompletableFuture<PrejoinSession.Ensure> backend=new CompletableFuture<>();
        final CompletableFuture<Boolean> allowed=new CompletableFuture<>();
        String requestedWorld,requestedServer;
        @Override public CompletionStage<PrejoinSession.Ensure> ensure(String world){ensureCalls++;requestedWorld=world;return backend;}
        @Override public CompletionStage<Boolean> authorize(String server){authorizeCalls++;requestedServer=server;return allowed;}
    }
    private static final class Context implements AutoCloseable {
        final ScheduledExecutorService scheduler=Executors.newSingleThreadScheduledExecutor(task->{Thread thread=new Thread(task,"prejoin-self-test");thread.setDaemon(true);return thread;});
        final Wire wire;
        final Controller controller=new Controller();
        final AtomicBoolean active=new AtomicBoolean(true);
        final AtomicLong clock=new AtomicLong();
        final List<String> failures=new ArrayList<>();
        final PrejoinSession session;
        Context(boolean modern,int count){this(modern,worlds(count));}
        Context(boolean modern,List<PrejoinProtocol.World> worlds){
            wire=new Wire(modern);session=new PrejoinSession(NONCE,worlds,wire,controller,scheduler,active::get,clock::get,failures::add);session.start();
        }
        void select(){
            if(wire.modern)wire.respond(wire.first("catalog"),reply("select",",\"world_id\":\"1\""));
            else session.legacyReply(reply("select",",\"world_id\":\"1\""));
        }
        void ready(){controller.backend.complete(new PrejoinSession.Ensure(true,"world-1"));controller.allowed.complete(true);}
        @Override public void close(){session.close();scheduler.shutdownNow();}
    }

    public static void main(String[] args) throws Exception {
        List<PrejoinProtocol.World> large=new ArrayList<>();
        for(int i=1;i<=256;i++)large.add(new PrejoinProtocol.World(Integer.toString(i),"<>\\\"😀".repeat(160),true));
        List<JsonObject> pages=PrejoinProtocol.catalog(NONCE,large);
        require(pages.size()==16,"all registered world pages must be queued in bounded chunks");
        String emojiName=PrejoinProtocol.name("😀".repeat(100));
        require(emojiName.length()==160 && emojiName.codePointCount(0,emojiName.length())==80,"display names must fit all client UTF-16 bounds without splitting an emoji");
        require(PrejoinProtocol.name("x".repeat(159)+"😀tail").equals("x".repeat(159)),"name truncation must stop before a surrogate pair that exceeds the bound");
        for(int page=0;page<pages.size();page++){
            require(pages.get(page).get("page").getAsInt()==page && pages.get(page).get("pages").getAsInt()==16,"zero-based page metadata must be stable");
            require(PrejoinProtocol.encode(pages.get(page)).length<=16384,"Unicode/escaped world names must fit the legacy-safe payload limit");
        }
        require(PrejoinProtocol.reply(reply("select",",\"world_id\":\"1\""),NONCE).get("world_id").getAsString().equals("1"),"canonical selection packet vector must decode");
        require(PrejoinProtocol.reply(reply("ack",",\"sequence\":2"),NONCE).get("sequence").getAsInt()==2,"wait ACK vector must decode");
        require(!PrejoinProtocol.reply(reply("ack",""),NONCE).has("sequence"),"ready ACK has no sequence field");
        for(byte[] raw:List.of(reply("select",",\"world_id\":\"01\""),reply("select",",\"world_id\":\"lobby\""),
                reply("select",",\"world_id\":\"1\",\"uuid\":\"untrusted\""),reply("ack",",\"sequence\":1.0"),
                reply("ack",",\"sequence\":-1"),reply("ack",",\"nonce\":\""+NONCE+"\""),
                reply("ack","").clone(),new byte[]{(byte)0xff},new byte[16385],"{} {}".getBytes(StandardCharsets.UTF_8))){
            if(Arrays.equals(raw,reply("ack","")))raw=new String(raw,StandardCharsets.UTF_8).replace(NONCE,"b".repeat(32)).getBytes(StandardCharsets.UTF_8);
            invalid(raw);
        }

        try(Context context=new Context(true,17)){
            require(context.wire.history.stream().filter(value->value.message().get("type").getAsString().equals("catalog")).count()==2,"all catalog pages must precede selection");
            context.select();
            require(context.controller.ensureCalls==1 && context.controller.requestedWorld.equals("1"),"only the selected world starts");
            require(context.wire.pending.stream().anyMatch(value->value.message().get("type").getAsString().equals("wait")),"a login wait anchor must exist before the catalog callback ends");
            context.wire.respond(context.wire.first("catalog"),reply("select",",\"world_id\":\"1\""));
            require(context.controller.ensureCalls==1,"same selection on another catalog page is idempotent");
            Pending oldWait=context.wire.first("wait");context.clock.set(Duration.ofSeconds(3).toNanos());context.session.tick();
            int sequence=oldWait.message().get("sequence").getAsInt();context.wire.respond(oldWait,reply("ack",",\"sequence\":"+sequence));
            require(!context.session.selection().isDone() && !context.wire.pending.isEmpty(),"waiting ACK must not finish login or drain the anchor before backend readiness");
            context.controller.backend.complete(new PrejoinSession.Ensure(true,"world-1"));
            require(context.controller.authorizeCalls==1 && !context.session.selection().isDone(),"backend readiness must still require current authorization");
            context.controller.allowed.complete(true);
            for(Pending value:new ArrayList<>(context.wire.pending))if(value.message().get("type").getAsString().equals("wait")){
                context.wire.respond(value,reply("ack",",\"sequence\":"+value.message().get("sequence").getAsInt()));
            }
            require(!context.session.selection().isDone(),"all warmup ACKs alone cannot route a player");
            context.wire.respond(context.wire.first("ready"),reply("ack",""));
            require(context.session.selection().join().equals("world-1") && context.wire.closed,"ready ACK routes directly to the approved saved world and releases transport");
        }
        try(Context context=new Context(true,1)){
            context.wire.respond(context.wire.first("catalog"),null);
            require(context.failures.size()==1 && context.failures.getFirst().contains("CurseForge") && context.session.selection().isCompletedExceptionally(),"missing modern component must disconnect clearly without fallback");
        }
        try(Context context=new Context(true,17)){
            context.select();context.ready();
            for(Pending value:new ArrayList<>(context.wire.pending))if(value.message().get("type").getAsString().equals("wait"))
                context.wire.respond(value,reply("ack",",\"sequence\":"+value.message().get("sequence").getAsInt()));
            context.wire.respond(context.wire.first("ready"),reply("ack",""));
            require(!context.session.selection().isDone(),"a quick ready ACK cannot switch protocol while another catalog LOGIN query remains unanswered");
            context.wire.respond(context.wire.first("catalog"),reply("select",",\"world_id\":\"1\""));
            require(context.session.selection().join().equals("world-1"),"the last valid outstanding response completes direct routing without stale LOGIN packets");
        }
        try(Context context=new Context(false,1)){
            context.clock.set(Duration.ofSeconds(12).toNanos());context.session.tick();
            require(context.failures.size()==1 && context.failures.getFirst().contains("CurseForge"),"missing legacy component must time out with an update instruction");
        }
        try(Context context=new Context(true,1)){
            context.wire.respond(context.wire.first("catalog"),reply("cancel",""));
            require(context.controller.ensureCalls==0 && context.session.selection().isCompletedExceptionally(),"cancel never starts or selects a fallback world");
        }
        try(Context context=new Context(false,List.of(new PrejoinProtocol.World("1","Saved world",true),new PrejoinProtocol.World("2","Unavailable",false)))){
            context.session.legacyReply(reply("select",",\"world_id\":\"2\""));
            require(context.controller.ensureCalls==0 && context.session.selection().isCompletedExceptionally(),"unavailable worlds cannot be requested through a forged legacy payload");
        }
        try(Context context=new Context(false,1)){
            context.session.legacyReply(new String(reply("select",",\"world_id\":\"1\""),StandardCharsets.UTF_8).replace(NONCE,"b".repeat(32)).getBytes(StandardCharsets.UTF_8));
            require(context.controller.ensureCalls==0 && context.wire.closed,"another connection's nonce never routes a legacy player");
        }
        try(Context context=new Context(false,1)){
            int sequence=context.wire.last("wait").message().get("sequence").getAsInt();context.session.legacyReply(reply("ack",",\"sequence\":"+sequence));
            context.clock.set(Duration.ofSeconds(121).toNanos());context.session.tick();
            require(context.failures.getFirst().contains("超时") && context.controller.ensureCalls==0,"selection lifetime is bounded without auto-selecting a world");
        }
        try(Context context=new Context(false,1)){
            context.select();context.clock.set(Duration.ofSeconds(599).toNanos());context.session.tick();
            require(context.failures.isEmpty() && !context.session.selection().isDone(),"large packs retain the selection anchor while warming up before 600 seconds");
            context.clock.set(Duration.ofSeconds(601).toNanos());context.session.tick();
            require(context.failures.getFirst().contains("启动超时") && context.session.selection().isCompletedExceptionally(),"warmup lifetime is bounded and has no lobby fallback");
        }
        try(Context context=new Context(false,1)){
            context.select();context.controller.backend.complete(new PrejoinSession.Ensure(true,"world-99"));
            require(context.controller.authorizeCalls==0 && context.wire.closed,"a controller target must match the selected saved world exactly");
        }
        try(Context context=new Context(true,1)){
            context.select();context.controller.backend.complete(new PrejoinSession.Ensure(true,"world-1"));context.controller.allowed.complete(false);
            require(context.session.selection().isCompletedExceptionally() && context.wire.history.stream().noneMatch(value->value.message().get("type").getAsString().equals("ready")),"a revoked whitelist prevents ready and routing");
        }
        try(Context context=new Context(false,1)){
            context.select();context.ready();context.session.legacyReply(reply("ack",""));
            require(context.session.selection().join().equals("world-1"),"legacy pre-world adapter follows the same direct route without loading a lobby");
        }
        try(Context context=new Context(true,1)){
            context.select();context.active.set(false);context.session.tick();context.ready();
            require(context.session.selection().isCompletedExceptionally() && context.wire.closed,"disconnected connections cannot be revived by a late backend result");
        }

        for (boolean modern:List.of(true,false)) {
            try(Context context=new Context(modern,1)) {
                List<String> loginDenials=new ArrayList<>();
                context.session.selection().exceptionally(error->{
                    loginDenials.add(PrejoinSession.failureMessage(new java.util.concurrent.CompletionException(error),PrejoinSession.CONTROLLER_UNAVAILABLE));
                    return null;
                });
                context.select();
                JsonObject denied=new JsonObject();denied.addProperty("code","insufficient_memory");
                context.controller.backend.completeExceptionally(new java.util.concurrent.CompletionException(ControllerFailure.fromHttp("ensure",503,denied)));
                require(loginDenials.size()==1 && loginDenials.getFirst().contains("内存不足"),"the actual selection future must preserve controller memory refusal through nested async completion");
                require(context.failures.size()==1 && loginDenials.getFirst().equals(context.failures.getFirst()),"the login denial and session failure must carry one consistent reason despite callback order");
                require(!loginDenials.getFirst().contains("更新客户端") && context.controller.authorizeCalls==0 && context.wire.closed,"server resource refusal must never blame the client or route to any backend");
            }
        }
        try(Context context=new Context(true,1)) {
            context.select();context.controller.backend.complete(new PrejoinSession.Ensure(true,"world-1"));
            JsonObject denied=new JsonObject();denied.addProperty("code","not_whitelisted");
            context.controller.allowed.completeExceptionally(ControllerFailure.fromHttp("authorize",403,denied));
            require(context.failures.getFirst().contains("白名单") && context.session.selection().isCompletedExceptionally(),"a real authorization failure remains distinct and fail-closed");
        }
        String privateFailure="D:/private/config.json credential-example";
        require(PrejoinSession.failureMessage(new java.util.concurrent.CompletionException(new IllegalStateException(privateFailure)),PrejoinSession.CONTROLLER_UNAVAILABLE).equals(PrejoinSession.CONTROLLER_UNAVAILABLE),"untyped exception paths and credentials cannot be copied into a client denial");

        List<byte[]> captured=new ArrayList<>();AtomicBoolean disconnected=new AtomicBoolean();
        LegacyPrejoinHandler handler=new LegacyPrejoinHandler(captured::add,()->disconnected.set(true));
        EmbeddedChannel channel=new EmbeddedChannel(handler);
        try {
            byte[] value=reply("select",",\"world_id\":\"1\"");PluginMessagePacket ours=new PluginMessagePacket(PrejoinProtocol.CHANNEL,Unpooled.wrappedBuffer(value));
            require(!channel.writeInbound(ours) && ours.refCnt()==0 && Arrays.equals(captured.getFirst(),value),"legacy adapter owns/releases exactly its channel payload");
            PluginMessagePacket foreign=new PluginMessagePacket("FML|HS",Unpooled.wrappedBuffer(new byte[]{1,2,3}));
            require(channel.writeInbound(foreign) && channel.readInbound()==foreign && foreign.refCnt()==1,"Forge handshake packets must pass unchanged to the original handler");foreign.release();
            PluginMessagePacket oversized=new PluginMessagePacket(PrejoinProtocol.CHANNEL,Unpooled.wrappedBuffer(new byte[16385]));channel.writeInbound(oversized);
            require(captured.getLast()==null && oversized.refCnt()==0,"oversized owned messages fail without unbounded copy or leaked buffers");
        } finally {channel.finishAndReleaseAll();}
        require(disconnected.get(),"channel teardown must cancel its connection's selection");
        System.out.println("PASS: "+checks+" pre-world selector protocol/state/Netty checks; no live game worlds");
    }
}
