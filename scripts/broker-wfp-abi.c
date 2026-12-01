/* Read-only compiler ABI probe: prints sizes/offsets; calls no WFP API. */
#define _WIN32_WINNT 0x0A00
#include <windows.h>
#include <fwpmu.h>
#include <stddef.h>
#include <stdio.h>
int main(void) {
    printf("{\"Session.size\":%zu,\"Value.size\":%zu,\"Condition.size\":%zu,\"Range.size\":%zu,\"Filter.size\":%zu,"
           "\"Session.flags\":%zu,\"Session.sid\":%zu,\"Condition.value\":%zu,\"Filter.layer\":%zu,\"Filter.conditions\":%zu,"
           "\"Filter.action\":%zu,\"Filter.context\":%zu,\"Filter.reserved\":%zu,\"Filter.id\":%zu,\"Filter.effective\":%zu}\n",
           sizeof(FWPM_SESSION0),sizeof(FWP_VALUE0),sizeof(FWPM_FILTER_CONDITION0),sizeof(FWP_RANGE0),sizeof(FWPM_FILTER0),
           offsetof(FWPM_SESSION0,flags),offsetof(FWPM_SESSION0,sid),offsetof(FWPM_FILTER_CONDITION0,conditionValue),offsetof(FWPM_FILTER0,layerKey),
           offsetof(FWPM_FILTER0,filterCondition),offsetof(FWPM_FILTER0,action),offsetof(FWPM_FILTER0,rawContext),offsetof(FWPM_FILTER0,reserved),
           offsetof(FWPM_FILTER0,filterId),offsetof(FWPM_FILTER0,effectiveWeight));
    return 0;
}
