#include "ModHubOptCommandlet.h"
#include "AssetRegistry/AssetRegistryModule.h"
#include "Blueprint/UserWidget.h"
#include "EdGraph/EdGraph.h"
#include "EdGraph/EdGraphNode.h"
#include "EdGraph/EdGraphPin.h"
#include "Engine/Blueprint.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"

UModHubOptCommandlet::UModHubOptCommandlet()
{
    IsClient = false; IsEditor = true; IsServer = false; LogToConsole = true;
}

static void DumpGraph(UEdGraph* Graph, FString& Out)
{
    if (!Graph) return;
    Out += FString::Printf(TEXT("  --- GRAPH: %s (%d nodes) ---\n"), *Graph->GetName(), Graph->Nodes.Num());
    TMap<UEdGraphNode*, int32> NodeIdx;
    for (int32 i = 0; i < Graph->Nodes.Num(); ++i) NodeIdx.Add(Graph->Nodes[i], i);
    for (int32 i = 0; i < Graph->Nodes.Num(); ++i)
    {
        UEdGraphNode* Node = Graph->Nodes[i];
        if (!Node) continue;
        FString Title = Node->GetNodeTitle(ENodeTitleType::ListView).ToString().Replace(TEXT("\n"), TEXT(" | "));
        Out += FString::Printf(TEXT("    Node[%d] (%s) Title=\"%s\" Name=\"%s\"\n"),
            i, *Node->GetClass()->GetName(), *Title, *Node->GetName());
        for (UEdGraphPin* Pin : Node->Pins)
        {
            if (!Pin || Pin->bHidden) continue;
            FString Dir = (Pin->Direction == EGPD_Input) ? TEXT("IN ") : TEXT("OUT");
            FString Links;
            for (UEdGraphPin* L : Pin->LinkedTo)
            {
                if (!L || !L->GetOwningNode()) continue;
                int32* T = NodeIdx.Find(L->GetOwningNode());
                Links += FString::Printf(TEXT(" -> Node[%d].%s"), T ? *T : -1, *L->PinName.ToString());
            }
            FString Def;
            if (!Pin->DefaultValue.IsEmpty()) Def += FString::Printf(TEXT(" def=\"%s\""), *Pin->DefaultValue);
            if (Pin->DefaultObject) Def += FString::Printf(TEXT(" defObj=%s"), *Pin->DefaultObject->GetName());
            Out += FString::Printf(TEXT("      %s %-22s%s%s\n"), *Dir, *Pin->PinName.ToString(), *Def, *Links);
        }
    }
}

int32 UModHubOptCommandlet::Main(const FString& Params)
{
    FString OutFile = TEXT("dump.txt");
    FParse::Value(*Params, TEXT("Out="), OutFile);

    FAssetRegistryModule& ARM = FModuleManager::LoadModuleChecked<FAssetRegistryModule>(TEXT("AssetRegistry"));
    ARM.Get().SearchAllAssets(true);
    TArray<FAssetData> Assets;
    ARM.Get().GetAssetsByPath(FName(TEXT("/Game/ModHub/Core")), Assets, true);
    Assets.Sort([](const FAssetData& A, const FAssetData& B) { return A.AssetName.LexicalLess(B.AssetName); });

    FString Out;
    Out.Reserve(1024 * 1024 * 2);
    for (const FAssetData& AD : Assets)
    {
        if (UBlueprint* BP = Cast<UBlueprint>(AD.GetAsset()))
        {
            Out += FString::Printf(TEXT("\nASSET: %s\n"), *BP->GetPathName());
            TArray<UEdGraph*> Graphs;
            BP->GetAllGraphs(Graphs);
            for (UEdGraph* G : Graphs) DumpGraph(G, Out);
        }
    }
    FFileHelper::SaveStringToFile(Out, *(FPaths::ProjectDir() / OutFile), FFileHelper::EEncodingOptions::ForceUTF8);
    UE_LOG(LogTemp, Display, TEXT("Dumped %s"), *OutFile);
    return 0;
}
