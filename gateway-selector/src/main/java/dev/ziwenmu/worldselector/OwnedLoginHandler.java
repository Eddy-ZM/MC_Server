package dev.ziwenmu.worldselector;

import com.velocitypowered.proxy.protocol.packet.LoginPluginMessagePacket;
import com.velocitypowered.proxy.protocol.packet.LoginPluginResponsePacket;
import io.netty.buffer.ByteBufUtil;
import io.netty.buffer.Unpooled;
import io.netty.channel.ChannelHandlerContext;
import io.netty.channel.ChannelInboundHandlerAdapter;
import io.netty.util.ReferenceCountUtil;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ThreadLocalRandom;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Consumer;

/** After-premium LOGIN queries for the hash-pinned proxy's AuthSessionHandler.
 *
 * Velocity's public PreLogin query queue runs before Mojang authentication.
 * At premium LoginEvent the active AuthSessionHandler no longer dispatches its
 * replies, so this adapter owns only IDs allocated for our exact channel.
 */
final class OwnedLoginHandler extends ChannelInboundHandlerAdapter implements AutoCloseable {
    private final Map<Integer,Consumer<byte[]>> replies = new ConcurrentHashMap<>();
    private final AtomicInteger sequence;
    private final AtomicBoolean closed = new AtomicBoolean();
    private final Runnable disconnected;

    OwnedLoginHandler(Runnable disconnected) {
        this(ThreadLocalRandom.current().nextInt(0x20000000,0x30000000),disconnected);
    }
    OwnedLoginHandler(int first,Runnable disconnected) {
        sequence=new AtomicInteger(first);this.disconnected=disconnected;
    }

    LoginPluginMessagePacket query(byte[] raw,Consumer<byte[]> reply) {
        if (closed.get() || raw.length==0 || raw.length>PrejoinProtocol.MAX_PAYLOAD || replies.size()>=32) throw new IllegalStateException();
        int id=sequence.incrementAndGet();
        if(id<0 || replies.putIfAbsent(id,reply)!=null)throw new IllegalStateException();
        return new LoginPluginMessagePacket(id,PrejoinProtocol.CHANNEL,Unpooled.wrappedBuffer(raw));
    }

    int pending(){return replies.size();}

    @Override public void channelRead(ChannelHandlerContext context,Object message) throws Exception {
        if(message instanceof LoginPluginResponsePacket packet){
            Consumer<byte[]> reply=replies.remove(packet.getId());
            if(reply!=null){
                try {
                    int size=packet.isSuccess()?packet.content().readableBytes():0;
                    reply.accept(packet.isSuccess() && size>0 && size<=PrejoinProtocol.MAX_PAYLOAD
                            ?ByteBufUtil.getBytes(packet.content()):null);
                } finally {ReferenceCountUtil.release(message);}
                return;
            }
        }
        context.fireChannelRead(message);
    }

    @Override public void channelInactive(ChannelHandlerContext context) throws Exception {
        close();disconnected.run();context.fireChannelInactive();
    }
    @Override public void handlerRemoved(ChannelHandlerContext context) throws Exception {
        if(!closed.get()){close();disconnected.run();}
    }
    @Override public void close(){closed.set(true);replies.clear();}
}
