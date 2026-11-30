package dev.mcws.client;

import net.minecraft.network.FriendlyByteBuf;
import net.minecraft.network.protocol.login.custom.CustomQueryAnswerPayload;

public record SelectorAnswer(byte[] data) implements CustomQueryAnswerPayload {
    public SelectorAnswer { data=data.clone(); }
    @Override public void write(FriendlyByteBuf output) { output.writeBytes(data); }
}
