package dev.ziwenmu.worldselector;

import com.velocitypowered.api.network.ProtocolVersion;
import com.velocitypowered.proxy.protocol.ProtocolUtils.Direction;
import com.velocitypowered.proxy.protocol.StateRegistry;
import com.velocitypowered.proxy.protocol.netty.MinecraftDecoder;
import com.velocitypowered.proxy.protocol.netty.MinecraftEncoder;
import com.velocitypowered.proxy.protocol.packet.LoginPluginMessagePacket;
import com.velocitypowered.proxy.protocol.packet.LoginPluginResponsePacket;
import com.velocitypowered.proxy.protocol.packet.PluginMessagePacket;
import io.netty.buffer.ByteBuf;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import io.netty.channel.embedded.EmbeddedChannel;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;

/** Actual hash-pinned Velocity codecs and owned packet/buffer lifecycle. */
public final class PrejoinPacketSelfTest {
    private static int checks;
    private static void require(boolean condition,String message){if(!condition)throw new AssertionError(message);checks++;}
    private static MinecraftEncoder encoder(Direction direction,ProtocolVersion version,StateRegistry state){
        MinecraftEncoder result=new MinecraftEncoder(direction);result.setProtocolVersion(version);result.setState(state);return result;
    }
    private static MinecraftDecoder decoder(Direction direction,ProtocolVersion version,StateRegistry state){
        MinecraftDecoder result=new MinecraftDecoder(direction);result.setProtocolVersion(version);result.setState(state);return result;
    }
    private static byte[] raw(){return "{\"v\":1,\"type\":\"select\",\"nonce\":\"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\",\"world_id\":\"1\"}".getBytes(StandardCharsets.UTF_8);}

    public static void main(String[] args){
        for(ProtocolVersion version:List.of(ProtocolVersion.getProtocolVersion(760),ProtocolVersion.MINECRAFT_1_20,
                ProtocolVersion.getProtocolVersion(767),ProtocolVersion.MINECRAFT_26_1)){
            require(version.isSupported(),"registered modern profile must be supported by the pinned proxy");
            List<byte[]> replies=new ArrayList<>();AtomicBoolean disconnected=new AtomicBoolean();
            OwnedLoginHandler owner=new OwnedLoginHandler(0x20000000,()->disconnected.set(true));
            EmbeddedChannel server=new EmbeddedChannel(encoder(Direction.CLIENTBOUND,version,StateRegistry.LOGIN),
                    decoder(Direction.SERVERBOUND,version,StateRegistry.LOGIN),owner);
            EmbeddedChannel client=new EmbeddedChannel(encoder(Direction.SERVERBOUND,version,StateRegistry.LOGIN),
                    decoder(Direction.CLIENTBOUND,version,StateRegistry.LOGIN));
            try{
                byte[] payload=PrejoinProtocol.encode(PrejoinProtocol.catalog("a".repeat(32),List.of(new PrejoinProtocol.World("1","Saved 世界",true))).getFirst());
                LoginPluginMessagePacket query=owner.query(payload,replies::add);int id=query.getId();
                require(server.writeOutbound(query),"premium-stage owner must produce a native LOGIN query");
                ByteBuf request=server.readOutbound();require(client.writeInbound(request),"actual clientbound LOGIN registry must decode the query");
                LoginPluginMessagePacket received=client.readInbound();
                require(received.getId()==id && received.getChannel().equals(PrejoinProtocol.CHANNEL) && Arrays.equals(ByteBufUtil.getBytes(received.content()),payload),
                        "query transaction/channel/body must survive actual Velocity encoding");received.release();
                LoginPluginResponsePacket response=new LoginPluginResponsePacket(id,true,Unpooled.wrappedBuffer(raw()));
                require(client.writeOutbound(response),"actual client LOGIN response must encode");
                ByteBuf packet=client.readOutbound();require(!server.writeInbound(packet),"owned reply must be consumed before the waiting AuthSessionHandler");
                require(replies.size()==1 && Arrays.equals(replies.getFirst(),raw()) && owner.pending()==0,
                        "only the matching query ID dispatches and releases its callback");
                int foreign=id+77;
                client.writeOutbound(new LoginPluginResponsePacket(foreign,true,Unpooled.wrappedBuffer(new byte[]{7,8})));
                require(server.writeInbound((Object)client.readOutbound()),"another plugin's LOGIN response must pass unchanged");
                LoginPluginResponsePacket forwarded=server.readInbound();
                require(forwarded.getId()==foreign && forwarded.refCnt()>0 && replies.size()==1,"unowned IDs must not be claimed or released early");forwarded.release();
                LoginPluginMessagePacket missing=owner.query(payload,replies::add);
                client.writeOutbound(new LoginPluginResponsePacket(missing.getId(),false,Unpooled.buffer(1)));
                require(!server.writeInbound((Object)client.readOutbound()) && replies.getLast()==null,"unmodified clients' not-understood query response must reach the update-client path");missing.release();
                LoginPluginMessagePacket oversized=owner.query(payload,replies::add);
                server.writeInbound(new LoginPluginResponsePacket(oversized.getId(),true,Unpooled.wrappedBuffer(new byte[PrejoinProtocol.MAX_PAYLOAD+1])));
                require(replies.getLast()==null && owner.pending()==0,"oversized owned replies must fail without exposing an unbounded body");oversized.release();
                LoginPluginMessagePacket pending=owner.query(payload,replies::add);pending.release();
                server.close();require(disconnected.get() && owner.pending()==0,"closing an actual Netty LOGIN pipeline cancels all remaining owned query state");
            }finally{server.finishAndReleaseAll();client.finishAndReleaseAll();}
        }
        for(ProtocolVersion version:List.of(ProtocolVersion.MINECRAFT_1_7_2,ProtocolVersion.MINECRAFT_1_12_2)){
            List<byte[]> replies=new ArrayList<>();LegacyPrejoinHandler owner=new LegacyPrejoinHandler(replies::add,()->{});
            EmbeddedChannel server=new EmbeddedChannel(encoder(Direction.CLIENTBOUND,version,StateRegistry.PLAY),decoder(Direction.SERVERBOUND,version,StateRegistry.PLAY),owner);
            EmbeddedChannel client=new EmbeddedChannel(encoder(Direction.SERVERBOUND,version,StateRegistry.PLAY),decoder(Direction.CLIENTBOUND,version,StateRegistry.PLAY));
            try{
                byte[] payload=PrejoinProtocol.encode(PrejoinProtocol.waitMessage("a".repeat(32),"请选择存档",1));
                server.writeOutbound(new PluginMessagePacket(PrejoinProtocol.CHANNEL,Unpooled.wrappedBuffer(payload)));
                require(client.writeInbound((Object)server.readOutbound()),"legacy pre-JoinGame owned payload must decode in the real PLAY registry");
                PluginMessagePacket received=client.readInbound();
                require(received.getChannel().equals(PrejoinProtocol.CHANNEL) && Arrays.equals(ByteBufUtil.getBytes(received.content()),payload),"legacy 1.7 short-length and 1.12 payload framing must preserve raw JSON");received.release();
                client.writeOutbound(new PluginMessagePacket(PrejoinProtocol.CHANNEL,Unpooled.wrappedBuffer(raw())));
                require(!server.writeInbound((Object)client.readOutbound()) && Arrays.equals(replies.getFirst(),raw()),"legacy selection must be captured before InitialConnectSessionHandler drops pre-backend plugin messages");
                client.writeOutbound(new PluginMessagePacket("FML|HS",Unpooled.wrappedBuffer(new byte[]{1,2,3})));
                require(server.writeInbound((Object)client.readOutbound()),"unrelated Forge handshake must remain owned by Velocity/Forge");
                PluginMessagePacket foreign=server.readInbound();require(foreign.getChannel().equals("FML|HS"),"legacy adapter cannot rename another channel");foreign.release();
            }finally{server.finishAndReleaseAll();client.finishAndReleaseAll();}
        }
        System.out.println("PASS: "+checks+" pinned Velocity LOGIN/PLAY codec and owned-handler lifecycle checks");
    }
}
