package dev.mcws.client.mixin;

import dev.mcws.client.ClientBridge;
import dev.mcws.client.SelectorAnswer;
import dev.mcws.client.SelectorPayload;
import net.minecraft.client.multiplayer.ClientHandshakePacketListenerImpl;
import net.minecraft.network.Connection;
import net.minecraft.network.protocol.login.ClientboundCustomQueryPacket;
import net.minecraft.network.protocol.login.ServerboundCustomQueryAnswerPacket;
import org.spongepowered.asm.mixin.Final;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

@Mixin(value=ClientHandshakePacketListenerImpl.class,priority=2000)
public abstract class HandshakeMixin {
    @Shadow @Final private Connection connection;
    @Inject(method="handleCustomQuery",at=@At("HEAD"),cancellable=true)
    private void mcws$query(ClientboundCustomQueryPacket packet,CallbackInfo callback) {
        if (!(packet.payload() instanceof SelectorPayload payload)) return;
        ClientBridge.receive(connection,payload.data(),answer->connection.send(new ServerboundCustomQueryAnswerPacket(packet.transactionId(),new SelectorAnswer(answer))));
        callback.cancel();
    }
}
