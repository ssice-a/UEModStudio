
// Editor-only graph generator. No runtime C++, no modification to the shared library.
namespace ModHubV8
{
namespace Conflict
{
static constexpr int Limit=12, QuietFrames=6;
static const FName Meshes(TEXT("CWMeshes")), Assets(TEXT("CWAssets")), Tabs(TEXT("CWTabs")), Slots(TEXT("CWSlots")), Good(TEXT("CWQuiet"));
static const FName ArmFn(TEXT("CWCheckSteady")), PumpFn(TEXT("CWCheckActive"));
static const FName Target(TEXT("TargetMesh")), Index(TEXT("Index")), Mod(TEXT("ModIndex")), Id(TEXT("MaterialID"));
struct Flow : Graph {
    using Graph::Graph;
    Pin* Get(Node* V,FName P=Ret){return C.Pin(V,P,EGPD_Output);}
    void Wire(Pin* V,Node* To,FName P){ C.ConnectPins(V,C.Pin(To,P,EGPD_Input)); }
    Pin* Var(FName P,int X,int Y){return Get(C.MakeSelfVarGet(G,P,{double(X),double(Y)}),P);}
    Node* Array(FName Fn, Pin* V,int X,int Y){
        auto* A=C.MakeArrayCall(G,Fn,{double(X),double(Y)}); Wire(V,A,TEXT("TargetArray"));return A;
    }
    Pin* Item(Pin* V,Pin* I,int X,int Y){
        auto* A=Array(TEXT("Array_Get"),V,X,Y);Wire(I,A,Index);return Get(A,TEXT("Item"));
    }
    Pin* Op(FName F,Pin* A,Pin* B,int X,int Y,int Num=0){
        auto* D=C.MakeCall(G,UKismetMathLibrary::StaticClass(),F,{double(X),double(Y)});
        Wire(A,D,TEXT("A"));
        if(B) Wire(B,D,TEXT("B")); else C.SetDef(D,TEXT("B"),FString::FromInt(Num));
        return Get(D);
    }
    Node* If(Pin* P,int X,int Y){
        auto* V=C.MakeBranch(G,{double(X),double(Y)});Wire(P,V,TEXT("Condition"));return V;
    }
    Node* Call(UClass* Class,FName F,Pin* V,int X,int Y) {
        auto* D=C.MakeCall(G,Class,F,{double(X),double(Y)}); Wire(V,D,Self);return D;
    }
    Pin* Sk(FName F,Pin* V,int X,int Y){return Get(Call(USkinnedMeshComponent::StaticClass(),F,V,X,Y));}
    Pin* Flags(UClass* Tab,Pin* T,int X,int Y) {
        auto* F=C.MakeExtVarGet(G,Tab,TEXT("V8Slots"),{double(X),double(Y)});
        Wire(T,F,Self); return Get(F,TEXT("V8Slots"));
    }
    Pin* Length(int X,int Y){return Get(Array(TEXT("Array_Length"),Var(Meshes,X-220,Y),X,Y));}
    Node* Repair(Node* Start,Pin* M,Pin* S,Pin* Flag,int X,int Y,Node*& Clean) {
        auto* Read=Call(USkinnedMeshComponent::StaticClass(),TEXT("IsMaterialSectionShown"),M,X,Y);
        Wire(S,Read,Id); C.ConnectThen(Start,Read);
        auto* Want=Op(TEXT("Greater_IntInt"),Flag,nullptr,X+240,Y+260,0);
        Clean=If(Op(TEXT("NotEqual_BoolBool"),Get(Read),Want,X+490,Y+180),X+710,Y);
        C.ConnectThen(Read,Clean);
        auto* Write=Call(USkinnedMeshComponent::StaticClass(),TEXT("ShowMaterialSection"),M,X+970,Y);
        Wire(S,Write,Id); C.SetDef(Write,TEXT("SectionIndex"),TEXT("-1")); Wire(Want,Write,TEXT("bShow"));
        C.ConnectThen(Clean,Write);return Write;
    }
    void Steady(UClass* Tab){
        auto* M=Out(0,Target);auto* MI=Out(0,Mod);
        auto* One=If(Op(TEXT("EqualEqual_IntInt"),Sk(TEXT("GetNumLODs"),M,200,200),nullptr,470,200,1),710,0);
        C.ConnectThen(N[0],One);
        auto* Fallback=C.MakeSelfCall(G,TEXT("V8SyncSlots"),{960,740});
        C.ConnectExec(One,TEXT("else"),Fallback); Wire(M,Fallback,Target);Wire(MI,Fallback,Mod);
        auto* Button=TabAt(*this,MI,760,390);
        auto* Loop=C.MakeMacro(G,TEXT("ForEachLoop"),{1500,0});
        C.ConnectThen(One,Loop);Wire(Flags(Tab,Button,1220,390),Loop,TEXT("Array"));
        auto* S=Get(Loop,TEXT("Array Index"));auto* V=Get(Loop,TEXT("Array Element"));
        auto* Own=Op(TEXT("NotEqual_IntInt"),V,nullptr,1830,240);
        auto* InRange=Op(TEXT("Less_IntInt"),S,Sk(TEXT("GetNumMaterials"),M,1780,510),2070,430);
        auto* Check=If(Op(TEXT("BooleanAND"),Own,InRange,2310,280),2550,0);
        C.ConnectExec(Loop,TEXT("LoopBody"),Check);
        Node* Clean=nullptr;
        auto* Write=Repair(Check,M,S,V,2820,0,Clean);
        auto* Room=If(Op(TEXT("Less_IntInt"),Length(3970,490),nullptr,4210,360,Limit),4460,0);
        C.ConnectThen(Write,Room);
        Node* Tail=Room;
        int X=4700;
        auto Push=[&](FName A,Pin* Val){
            auto* Add=Array(TEXT("Array_Add"),Var(A,X-100,320),X,0);
            if(Val) Wire(Val,Add,TEXT("NewItem"));else C.SetDef(Add,TEXT("NewItem"),TEXT("0"));
            C.ConnectThen(Tail,Add);Tail=Add;X+=340;
        };
        Push(Meshes,M);Push(Assets,Sk(TEXT("GetSkinnedAsset"),M,4800,560));Push(Tabs,Button);Push(Slots,S);Push(Good,nullptr);
    }

    void Active(UBlueprint* Hub,UClass* Tab){
        auto* Snapshot=C.MakeLocalVarSet(G,Hub,TEXT("CWLast"),{650,0});
        Wire(Op(TEXT("Subtract_IntInt"),Length(180,290),nullptr,420,260,1),Snapshot,TEXT("CWLast"));
        C.ConnectThen(N[0],Snapshot);
        auto* Last=Get(C.MakeLocalVarGet(G,Hub,TEXT("CWLast"),{650,350}),TEXT("CWLast"));
        auto* Loop=C.MakeMacro(G,TEXT("ForLoop"),{900,0}); Wire(Last,Loop,TEXT("LastIndex")); C.ConnectThen(Snapshot,Loop);
        auto* I=Op(TEXT("Subtract_IntInt"),Last,Get(Loop,Index),1150,290);
        auto Entry=[&](FName A,int Y){return Item(Var(A,1230,Y),I,1450,Y);};
        auto* M=Entry(Meshes,470); auto* AssetAtArm=Entry(Assets,600);auto* T=Entry(Tabs,760);auto* S=Entry(Slots,900);
        auto* Q=Entry(Good,1040);
        TArray<Node*> Drop;
        auto* Live=IfValid(C,G,M,1680,0);Drop.Add(Live);
        C.ConnectExec(Loop,TEXT("LoopBody"),Live);
        auto* Owner=Get(Call(UActorComponent::StaticClass(),TEXT("GetOwner"),M,1960,420));
        auto* ValidOwner=IfValid(C,G,Owner,2180,0); Drop.Add(ValidOwner);C.ConnectThen(Live,ValidOwner);
        auto* ValidTab=IfValid(C,G,T,2620,0);Drop.Add(ValidTab); C.ConnectThen(ValidOwner,ValidTab);
        auto* Same=Op(TEXT("EqualEqual_ObjectObject"),Sk(TEXT("GetSkinnedAsset"),M,2700,470),AssetAtArm,2990,460);
        auto* Hidden=C.MakeExtVarGet(G,AActor::StaticClass(),TEXT("bHidden"),{2850,640});Wire(Owner,Hidden,Self);
        auto* NotHidden=C.MakeCall(G,UKismetMathLibrary::StaticClass(),TEXT("Not_PreBool"),{3090,630});
        Wire(Get(Hidden,TEXT("bHidden")),NotHidden,TEXT("A"));
        auto* Vis=Get(Call(USceneComponent::StaticClass(),TEXT("IsVisible"),M,3100,840));
        auto* Visible=Op(TEXT("BooleanAND"),Get(NotHidden),Vis,3340,710);
        auto* Recent=Call(UPrimitiveComponent::StaticClass(),TEXT("WasRecentlyRendered"),M,3080,1030);
        C.SetDef(Recent,TEXT("Tolerance"),TEXT("0.5"));
        auto* Pawn=Get(C.MakeCall(G,UGameplayStatics::StaticClass(),TEXT("GetPlayerPawn"),{2780,1230}));
        auto* Player=Op(TEXT("EqualEqual_ObjectObject"),Owner,Pawn,3120,1250);
        auto* Relevant=Op(TEXT("BooleanOR"),Player,Get(Recent),3390,1130);
        auto* Keep=If(Op(TEXT("BooleanAND"),Same,Op(TEXT("BooleanAND"),Visible,Relevant,3600,810),3840,540),4070,0);
        Drop.Add(Keep); C.ConnectThen(ValidTab,Keep);
        // The same tab keeps its slot array for its lifetime. Read the current sign, never cache the old state.
        auto* V=Item(Flags(Tab,T,3930,900),S,4240,890);
        auto* Owned=If(Op(TEXT("NotEqual_IntInt"),V,nullptr,4470,450),4720,0);
        Drop.Add(Owned); C.ConnectThen(Keep,Owned);
        Node* Clean=nullptr;
        auto* Write=Repair(Owned,M,S,V,5000,0,Clean);
        auto SetQuiet=[&](int X,int Y,Pin* Val){
            auto* Set=Array(TEXT("Array_Set"),Var(Good,X-150,Y+270),X,Y);
            Wire(I,Set,Index);
            if(Val) Wire(Val,Set,TEXT("Item"));else C.SetDef(Set,TEXT("Item"),TEXT("0"));
            return Set;
        };
        C.ConnectThen(Write,SetQuiet(6320,0,nullptr));
        auto* Next=Op(TEXT("Add_IntInt"),Q,nullptr,5880,930,1);
        auto* Wait=If(Op(TEXT("Less_IntInt"),Next,nullptr,6160,900,QuietFrames),6390,620);
        C.ConnectExec(Clean,TEXT("else"),Wait); C.ConnectThen(Wait,SetQuiet(6660,620,Next)); Drop.Add(Wait);
        Node* Tail=nullptr;
        int X=6700;
        for(FName Key : {Meshes,Assets,Tabs,Slots,Good}) {
            auto* R=Array(TEXT("Array_Remove"),Var(Key,X-100,1650),X,1330);
            Wire(I,R,TEXT("IndexToRemove"));
            if(Tail) C.ConnectThen(Tail,R); else for(auto* Br:Drop) C.ConnectExec(Br,TEXT("else"),R);
            Tail=R;X+=350;
        }
    }
};

static int Build(){
    FBPContext C;
    auto* H=Asset(TEXT("WBP_ModHub")); auto* T=Asset(TEXT("WBP_ModTabButton"));
    if(!H||!T||FBlueprintEditorUtils::FindNewVariableIndex(H,Meshes)!=INDEX_NONE) return 60;
    C.EnsureMemberVar(H,Meshes,C.ObjectType(USkinnedMeshComponent::StaticClass(),true));
    C.EnsureMemberVar(H,Assets,C.ObjectType(UObject::StaticClass(),true));
    C.EnsureMemberVar(H,Tabs,C.ObjectType(T->GeneratedClass.Get(),true));
    C.EnsureMemberVar(H,Slots,C.IntType(true)); C.EnsureMemberVar(H,Good,C.IntType(true));
    UK2Node_FunctionEntry *A=nullptr,*B=nullptr;
    C.GetOrCreateFunctionGraph(H,ArmFn,A);
    auto* P=C.GetOrCreateFunctionGraph(H,PumpFn,B);
    if(!A||!B||!P)return 61;
    A->CreateUserDefinedPin(Target,C.ObjectType(USkinnedMeshComponent::StaticClass()),EGPD_Output);
    A->CreateUserDefinedPin(Mod,C.IntType(),EGPD_Output);
    C.AddLocalVar(H,P,TEXT("CWLast"),C.IntType());
    FBlueprintEditorUtils::MarkBlueprintAsStructurallyModified(H);
    FKismetEditorUtilities::CompileBlueprint(H);
    Flow W(C,H,TEXT("EventGraph"),126), R(C,H,TEXT("ReconcileTrackedMeshes"),83),
         Steady(C,H,TEXT("CWCheckSteady"),1), Active(C,H,TEXT("CWCheckActive"),1);
    if(!C.bOk) return 62;
    W.Check(59,TEXT("TickPendingSave"));R.Check(79,TEXT("V8SyncSlots"));
    if(!C.bOk) return 63;
    Steady.Steady(T->GeneratedClass.Get()); Active.Active(H,T->GeneratedClass.Get());
    if(!C.bOk)return 64;
    auto* Check=C.MakeSelfCall(R.G,ArmFn,{7050,2400});
    R.Drop(79,79);C.ConnectExec(R.N[78],TEXT("else"),Check);
    R.Wire(R.Out(18,TEXT("Array Element")),Check,Target);R.Wire(R.Out(55,TEXT("Item")),Check,Mod);
    auto* Gate=W.If(W.Op(TEXT("Greater_IntInt"),W.Length(-380,3360),nullptr,-120,3360),120,3200);
    auto* Pump=C.MakeSelfCall(W.G,PumpFn,{400,3120});
    W.Cut(59);C.ConnectThen(W.N[59],Gate);C.ConnectThen(Gate,Pump);
    C.ConnectThen(Pump,W.N[104]);C.ConnectExec(Gate,TEXT("else"),W.N[104]);
    if(!C.bOk||!NoScans(C,H)||!C.CompileBlueprintChecked(H))return 65;
    if(!C.SaveObjectPackage(H)) return 66;
    UE_LOG(LogModHubV6,Display,TEXT("Conflict guard generated. Limit=%d QuietFrames=%d"),Limit,QuietFrames);
    return 0;
}
}
}
