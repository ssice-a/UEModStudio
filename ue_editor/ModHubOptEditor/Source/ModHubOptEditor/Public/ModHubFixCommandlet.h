#pragma once

#include "CoreMinimal.h"
#include "Commandlets/Commandlet.h"
#include "ModHubFixCommandlet.generated.h"

UCLASS()
class UModHubFixCommandlet : public UCommandlet
{
	GENERATED_BODY()

public:
	UModHubFixCommandlet();
	virtual int32 Main(const FString& Params) override;
};
