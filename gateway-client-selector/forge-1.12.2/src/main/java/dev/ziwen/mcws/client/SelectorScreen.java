package dev.ziwen.mcws.client;

import java.io.IOException;
import java.util.List;
import net.minecraft.client.gui.GuiButton;
import net.minecraft.client.gui.GuiScreen;

final class SelectorScreen extends GuiScreen {
    private final GuiScreen parent;private final ProtocolState state;
    private int page,rows,seen=-1;private String candidate;
    SelectorScreen(GuiScreen parent,ProtocolState state){this.parent=parent;this.state=state;}
    private int pages(){return Math.max(1,(state.worlds().size()+rows-1)/rows);}
    public void func_73866_w_(){
        rows=Math.max(1,Math.min(10,(field_146295_m-150)/24));page=Math.max(0,Math.min(page,pages()-1));seen=state.revision();field_146292_n.clear();
        int w=Math.min(520,field_146294_l-40),left=(field_146294_l-w)/2;List<ProtocolState.World> worlds=state.worlds();
        for(int i=0;i<rows;i++){int index=page*rows+i;if(index>=worlds.size())break;ProtocolState.World world=worlds.get(index);
            String label=(world.id.equals(candidate)?"> ":"")+"存档 #"+world.id+" · "+world.name+(world.available?"":"（不可用）");
            GuiButton button=new GuiButton(100+i,left,55+i*24,w,20,field_146289_q.func_78269_a(label,w-12));button.field_146124_l=world.available&&!state.chosen();field_146292_n.add(button);
        }
        GuiButton prev=new GuiButton(1,left,field_146295_m-70,75,20,"上一页");prev.field_146124_l=page>0&&!state.chosen();field_146292_n.add(prev);
        GuiButton next=new GuiButton(2,left+w-75,field_146295_m-70,75,20,"下一页");next.field_146124_l=page+1<pages()&&!state.chosen();field_146292_n.add(next);
        GuiButton enter=new GuiButton(3,left,field_146295_m-42,(w-8)/2,20,state.chosen()?"正在连接…":"进入存档");enter.field_146124_l=candidate!=null&&state.complete()&&!state.chosen();field_146292_n.add(enter);
        field_146292_n.add(new GuiButton(4,left+(w+8)/2,field_146295_m-42,(w-8)/2,20,"取消"));
    }
    protected void func_146284_a(GuiButton button)throws IOException{
        if(button.field_146127_k==4){state.cancel();return;}if(state.chosen())return;
        if(button.field_146127_k==1)page--;else if(button.field_146127_k==2)page++;else if(button.field_146127_k==3)state.choose(candidate);
        else if(button.field_146127_k>=100){List<ProtocolState.World> worlds=state.worlds();int index=page*rows+button.field_146127_k-100;if(index<worlds.size()&&worlds.get(index).available)candidate=worlds.get(index).id;}
        func_73866_w_();
    }
    public void func_73876_c(){if(parent!=null)parent.func_73876_c();if(seen!=state.revision())func_73866_w_();}
    public void func_73863_a(int x,int y,float partial){
        func_146276_q_();func_73732_a(field_146289_q,"选择存档",field_146294_l/2,16,0xffffff);
        func_73732_a(field_146289_q,"正版身份已验证 · 选择后直接进入存档",field_146294_l/2,34,0xb7c7ad);
        func_73732_a(field_146289_q,field_146289_q.func_78269_a(state.status(),Math.max(40,field_146294_l-30)),field_146294_l/2,field_146295_m-94,0xe0e0e0);
        func_73732_a(field_146289_q,(page+1)+" / "+pages(),field_146294_l/2,field_146295_m-64,0xb7c7ad);
        if(state.complete()&&state.worlds().isEmpty())func_73732_a(field_146289_q,"当前没有可进入的存档，请联系管理员。",field_146294_l/2,65,0xff9999);
        super.func_73863_a(x,y,partial);
    }
    public void func_146274_d()throws IOException{super.func_146274_d();try{int wheel=((Integer)Class.forName("org.lwjgl.input.Mouse").getMethod("getEventDWheel").invoke(null)).intValue();if(wheel!=0&&!state.chosen()){page=Math.max(0,Math.min(page+(wheel<0?1:-1),pages()-1));func_73866_w_();}}catch(ReflectiveOperationException ignored){}}
    protected void func_73869_a(char key,int code)throws IOException{if(code==1)state.cancel();else super.func_73869_a(key,code);}
    public boolean func_73868_f(){return false;}
}
